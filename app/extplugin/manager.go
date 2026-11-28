package extplugin

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// PluginTrustNote 是「插件」页上的说明：说实话，插件不是沙箱。
const PluginTrustNote = "外部插件以你本人的权限在本地运行，可读写本地文件，请仅安装可信来源。" +
	"声明的游戏操作指令须经授权，每次执行仍需二次确认（不支持跳过确认）。"

// Manager 管 HIRO_HOME/plugins 下装的外部插件：读清单、同意记录（approved.json）、启用 / 卸载、「管理插件」页。
type Manager struct {
	Home string
	Reg  *plugin.Registry
	// Permit supplies a host-owned registration gate and optional process environment.
	// It is called under the manager lock and must not call back into Manager.
	Permit func(id string) (env []string, allowed bool)
	// ShowInList can omit packages whose host integration is unavailable.
	ShowInList func(h plugin.Host, id string) bool

	mu        sync.Mutex
	installed map[string]*Manifest
	broken    map[string]string // 目录名 → 读不了的原因
	approvals map[string]Approval
	exts      map[string]*Ext

	// 「管理插件」页的表单
	src  string
	note string
}

func (m *Manager) dir() string           { return filepath.Join(m.Home, "plugins") }
func (m *Manager) approvalsPath() string { return filepath.Join(m.dir(), "approved.json") }

// Load 读出已装的插件，同意过（且清单没变出同意范围）的注册进注册表；不再符合的停掉、注销；没变的不重启。
func (m *Manager) Load() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.installed, m.broken, m.approvals = map[string]*Manifest{}, map[string]string{}, map[string]Approval{}
	if m.exts == nil {
		m.exts = map[string]*Ext{}
	}
	if b, err := os.ReadFile(m.approvalsPath()); err == nil {
		_ = json.Unmarshal(b, &m.approvals)
	}
	if m.approvals == nil {
		m.approvals = map[string]Approval{}
	}
	eligible := map[string]bool{}
	entries, _ := os.ReadDir(m.dir())
	for _, en := range entries {
		if !en.IsDir() || strings.HasPrefix(en.Name(), ".") {
			continue
		}
		man, err := LoadManifest(filepath.Join(m.dir(), en.Name()))
		if err != nil {
			m.broken[en.Name()] = err.Error()
			continue
		}
		m.installed[man.ID] = man
		eligible[man.ID] = m.reconcileLocked(man.ID)
	}
	for id, e := range m.exts {
		if !eligible[id] {
			e.Close()
			delete(m.exts, id)
			m.Reg.Remove(id)
		}
	}
}

// Refresh applies the same gate as Load and Approve without rereading manifests.
func (m *Manager) Refresh(id string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.reconcileLocked(id)
}

// State reports installation, consent for the current manifest, and registration.
func (m *Manager) State(id string) (installed, approved, enabled bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	man := m.installed[id]
	ap, ok := m.approvals[id]
	return man != nil, man != nil && ok && ap.Covers(man), m.exts[id] != nil
}

func (m *Manager) reconcileLocked(id string) bool {
	man := m.installed[id]
	ap, approved := m.approvals[id]
	if man != nil && approved && ap.Covers(man) {
		var env []string
		allowed := true
		if m.Permit != nil {
			env, allowed = m.Permit(id)
		}
		if allowed {
			m.enableLocked(man, ap, env)
			return true
		}
	}
	if e := m.exts[id]; e != nil {
		e.Close()
		delete(m.exts, id)
		m.Reg.Remove(id)
	}
	return false
}

// enableLocked 启用一个插件；已经在跑、清单和同意都没变的就留着（不打断它手上的请求）。
func (m *Manager) enableLocked(man *Manifest, ap Approval, env []string) {
	if old := m.exts[man.ID]; old != nil {
		if sameManifest(old.m, man) && sameApproval(old.ap, ap) && slices.Equal(old.env, env) {
			return
		}
		old.Close()
	}
	e := newExt(man, ap, m.Home, env)
	m.exts[man.ID] = e
	m.Reg.Add(e.Plugin())
}

func sameManifest(a, b *Manifest) bool {
	ja, _ := json.Marshal(a)
	jb, _ := json.Marshal(b)
	return a.Dir == b.Dir && string(ja) == string(jb)
}

func sameApproval(a, b Approval) bool {
	ja, _ := json.Marshal(a)
	jb, _ := json.Marshal(b)
	return string(ja) == string(jb)
}

func (m *Manager) saveApprovals() error {
	if err := os.MkdirAll(m.dir(), 0o755); err != nil {
		return err
	}
	b, _ := json.MarshalIndent(m.approvals, "", "  ")
	return os.WriteFile(m.approvalsPath(), b, 0o600)
}

// Install 从本机文件夹装一个插件：校验清单、先复制到临时目录再校验一遍，没问题才换掉旧版。
// 装上后（包括同一个 id 换了新包）都要重新同意才启用。
func (m *Manager) Install(src string) (*Manifest, error) {
	real, err := filepath.EvalSymlinks(src)
	if err != nil {
		return nil, fmt.Errorf("找不到插件文件夹：%w", err)
	}
	if abs, err := filepath.Abs(real); err == nil {
		real = abs
	}
	plugins := resolvedPath(m.dir())
	if inside(plugins, real) {
		return nil, fmt.Errorf("不能从已安装插件的目录里安装：%s", src)
	}
	if inside(real, plugins) {
		return nil, fmt.Errorf("插件文件夹不能包含初星助手的数据目录：%s", src)
	}
	man, err := LoadManifest(real)
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(m.dir(), 0o755); err != nil {
		return nil, err
	}
	dst := filepath.Join(m.dir(), man.ID)
	stage := filepath.Join(m.dir(), "."+man.ID+".installing")
	_ = os.RemoveAll(stage)
	if err := copyDir(real, stage); err != nil {
		_ = os.RemoveAll(stage)
		return nil, fmt.Errorf("复制插件失败：%w", err)
	}
	if staged, err := LoadManifest(stage); err != nil || staged.ID != man.ID {
		_ = os.RemoveAll(stage)
		return nil, fmt.Errorf("复制过去的插件不完整：%v", err)
	}
	m.mu.Lock()
	if e := m.exts[man.ID]; e != nil {
		e.Close()
		delete(m.exts, man.ID)
		m.Reg.Remove(man.ID)
	}
	delete(m.approvals, man.ID) // 新包要重新同意
	saveErr := m.saveApprovals()
	m.mu.Unlock()
	if saveErr != nil {
		_ = os.RemoveAll(stage)
		return nil, saveErr
	}
	old := filepath.Join(m.dir(), "."+man.ID+".old")
	_ = os.RemoveAll(old)
	if _, err := os.Stat(dst); err == nil {
		if err := os.Rename(dst, old); err != nil {
			_ = os.RemoveAll(stage)
			return nil, err
		}
	}
	if err := os.Rename(stage, dst); err != nil {
		_ = os.Rename(old, dst)
		return nil, err
	}
	_ = os.RemoveAll(old)
	m.Load()
	m.mu.Lock()
	defer m.mu.Unlock()
	if got := m.installed[man.ID]; got != nil {
		return got, nil
	}
	return nil, fmt.Errorf("装完读不到插件 %s 的清单", man.ID)
}

// resolvedPath 是 p 的绝对路径，能解开的符号链接都解开（p 不存在时解开最近的上级）。
func resolvedPath(p string) string {
	abs, err := filepath.Abs(p)
	if err != nil {
		return p
	}
	rest := ""
	for cur := abs; ; cur = filepath.Dir(cur) {
		if r, err := filepath.EvalSymlinks(cur); err == nil {
			return filepath.Join(r, rest)
		}
		if filepath.Dir(cur) == cur {
			return abs
		}
		rest = filepath.Join(filepath.Base(cur), rest)
	}
}

// inside 是 child 是否就是 parent 或在它里面。
func inside(parent, child string) bool {
	rel, err := filepath.Rel(parent, child)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator)) && !filepath.IsAbs(rel)
}

// copyDir 复制目录（跳过符号链接，免得把目录外的东西带进来）。
func copyDir(src, dst string) error {
	return filepath.WalkDir(src, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(src, p)
		target := filepath.Join(dst, rel)
		if d.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		if d.IsDir() {
			return os.MkdirAll(target, 0o755)
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		in, err := os.Open(p)
		if err != nil {
			return err
		}
		defer in.Close()
		out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, info.Mode().Perm())
		if err != nil {
			return err
		}
		if _, err := io.Copy(out, in); err != nil {
			out.Close()
			return err
		}
		return out.Close()
	})
}

// Approve 记下用户同意（按清单现在要的）并启用。
func (m *Manager) Approve(id string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	man := m.installed[id]
	if man == nil {
		return fmt.Errorf("没装 %s", id)
	}
	ap := Approval{Version: man.Version, Acts: append([]string{}, man.Acts...), Tools: len(man.Contributes.Tools) > 0, Context: man.Contributes.Context}
	old, had := m.approvals[id]
	m.approvals[id] = ap
	if err := m.saveApprovals(); err != nil {
		if had {
			m.approvals[id] = old
		} else {
			delete(m.approvals, id)
		}
		return err
	}
	m.reconcileLocked(id)
	return nil
}

// Remove 卸载：先删目录（删不了就原样报错，列表里还在，可以再点），再停掉、注销、去掉同意记录。
func (m *Manager) Remove(id string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if e := m.exts[id]; e != nil {
		e.Close()
		delete(m.exts, id)
	}
	m.Reg.Remove(id)
	if err := os.RemoveAll(filepath.Join(m.dir(), id)); err != nil {
		return fmt.Errorf("删不掉插件目录：%w", err)
	}
	delete(m.installed, id)
	delete(m.approvals, id)
	return m.saveApprovals()
}

// Dir 是已启用插件的目录（网页面板用）；没启用的为 ""。
func (m *Manager) Dir(id string) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	if e := m.exts[id]; e != nil {
		return e.m.Dir
	}
	return ""
}

// Close 关掉所有插件进程。
func (m *Manager) Close() {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, e := range m.exts {
		e.Close()
	}
}

// AgentTool 是一个插件给 agent 的工具。
type AgentTool struct {
	Name   string // 给模型的工具名：plugin_<id>_<name>
	Plugin string
	Tool   Tool
	Run    func(ctx context.Context, h plugin.Host, args map[string]any) hiroapi.Result
}

// AgentTools 是已启用插件给 agent 的全部工具（用户同意过「给 agent 工具」的）。
func (m *Manager) AgentTools() []AgentTool {
	m.mu.Lock()
	defer m.mu.Unlock()
	var out []AgentTool
	ids := make([]string, 0, len(m.exts))
	for id := range m.exts {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		e := m.exts[id]
		for _, t := range e.Tools() {
			name := t.Name
			out = append(out, AgentTool{
				Name:   "plugin_" + strings.ReplaceAll(id, "-", "_") + "_" + name,
				Plugin: e.m.Name,
				Tool:   t,
				Run: func(ctx context.Context, h plugin.Host, args map[string]any) hiroapi.Result {
					return e.CallTool(ctx, h, name, args)
				},
			})
		}
	}
	return uniqueTools(out)
}

// uniqueTools 去掉撞名的工具（两个插件拼出同一个工具名时都不给，免得模型选错）。
func uniqueTools(in []AgentTool) []AgentTool {
	n := map[string]int{}
	for _, t := range in {
		n[t.Name]++
	}
	var out []AgentTool
	for _, t := range in {
		if n[t.Name] == 1 {
			out = append(out, t)
		}
	}
	return out
}

// Panel 是「管理插件」页：已装的插件、要的权限、同意 / 卸载；从文件夹安装。
func (m *Manager) Panel(c *ui.Context, h plugin.Host) {
	m.mu.Lock()
	ids := make([]string, 0, len(m.installed))
	for id := range m.installed {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	m.mu.Unlock()
	if m.ShowInList != nil {
		ids = slices.DeleteFunc(ids, func(id string) bool { return !m.ShowInList(h, id) })
	}
	ui.Text(c, "外部插件").FontSize(15).FontWeight(650).TextColor(kit.Ink)
	kit.Note(c, PluginTrustNote)
	if len(ids) == 0 {
		kit.Note(c, "尚未安装外部插件。")
	}
	for _, id := range ids {
		m.mu.Lock()
		man := m.installed[id]
		ap, approved := m.approvals[id]
		on := m.exts[id] != nil
		approveLabel := "同意并启用"
		if m.Permit != nil {
			if _, allowed := m.Permit(id); !allowed {
				approveLabel = "同意"
			}
		}
		m.mu.Unlock()
		kit.Card(c).Key("ext-" + id).Children(func() {
			ui.Row(c).Gap(8).AlignItems(ui.Center).Children(func() {
				ui.Text(c, man.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
				ui.Text(c, man.ID+" "+man.Version).FontSize(11).TextColor(kit.Ink3)
				ui.Spacer(c)
				switch {
				case on:
					kit.Tag(c, "已启用", kit.Good, ui.RGBA(46, 158, 91, 0.12))
				case approved && !ap.Covers(man):
					kit.Tag(c, "权限已变更", kit.WarnInk, kit.WarnT)
				case approved:
					kit.Tag(c, "已授权 · 未启用", kit.Ink3, kit.Surface2)
				default:
					kit.Tag(c, "未授权", kit.Ink3, kit.Surface2)
				}
			})
			acts := "无"
			if len(man.Acts) > 0 {
				acts = strings.Join(man.Acts, "、")
			}
			kit.KV(c, "游戏操作", acts)
			if n := len(man.Contributes.Tools); n > 0 {
				kit.KV(c, "AI 工具", fmt.Sprintf("%d 个", n))
			}
			if man.Contributes.Context {
				kit.KV(c, "对话上下文", "已启用")
			}
			ui.Row(c).Gap(8).Children(func() {
				if (!approved || !ap.Covers(man)) && kit.Primary(c, approveLabel).Key("approve-"+id).Clicked() {
					if err := m.Approve(id); err != nil {
						m.note = err.Error()
					}
				}
				if kit.Secondary(c, "卸载").Key("remove-" + id).Clicked() {
					if err := m.Remove(id); err != nil {
						m.note = err.Error()
					}
				}
			})
		})
	}
	m.mu.Lock()
	broken := maps.Clone(m.broken)
	m.mu.Unlock()
	for id, reason := range broken {
		if m.ShowInList == nil || m.ShowInList(h, id) {
			ui.Text(c, id+"："+reason).FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
		}
	}
	kit.Section(c, "从文件夹安装")
	ui.Row(c).Gap(8).Children(func() {
		ui.TextInput(c, &m.src).Placeholder("插件目录路径（含 plugin.json）").FontSize(kit.FSmall).Grow(1)
		if kit.Secondary(c, "安装").Disabled(strings.TrimSpace(m.src) == "").Clicked() {
			if man, err := m.Install(strings.TrimSpace(m.src)); err != nil {
				m.note = err.Error()
			} else {
				m.note = "已安装「" + man.Name + "」，请确认权限后启用。"
				m.src = ""
			}
		}
	})
	if m.note != "" {
		kit.Note(c, m.note)
	}
}
