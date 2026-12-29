package extplugin

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// PluginTrustNote 是「插件」页上的说明：说实话，插件不是沙箱。
const PluginTrustNote = "外部插件以你本人的权限在电脑上运行，能读写你的文件、直接运行程序。" +
	"经初星助手发起的游戏操作，先要你同意它的权限，每次也会先问你；插件绕开助手自己做的事，助手管不住。"

// Manager 管 HIRO_HOME/plugins 下装的外部插件：读清单、同意记录（approved.json）、启用 / 卸载、「管理插件」页。
type Manager struct {
	Home string
	Reg  *plugin.Registry
	// Permit supplies a host-owned registration gate and optional process environment.
	// It is called under the manager lock and must not call back into Manager.
	Permit func(id string) (env []string, allowed bool)
	// ShowInList can omit packages whose host integration is unavailable.
	ShowInList func(h plugin.Host, id string) bool
	// AppVersion 是初星助手现在的版本（wire.go 给 mygo.App.Version()）；空（开发构建）时 requires.hiro 一律算满足。
	AppVersion string
	// OfficialURL 是官方插件清单的地址；空时只用安装包里带的那份（测试不连网）。
	OfficialURL string
	// HTTP、GOOS、GOARCH、Now 测试里可换；空时用缺省（本机平台、现在）。
	HTTP         *http.Client
	GOOS, GOARCH string
	Now          func() time.Time

	op            sync.Mutex // 装、更新、回退、卸载一次只做一个（锁顺序：op 在 mu 之前）
	check         sync.Mutex // 检查更新一次只查一个（后台自动查和手动「检查更新」排队，锁顺序：check 在 mu 之前）
	mu            sync.Mutex
	installed     map[string]*Manifest
	broken        map[string]string // 目录名 → 读不了的原因
	blocked       map[string]string // 插件 id → 不满足 requires.hiro 的原因（不启用）
	approvals     map[string]Approval
	exts          map[string]*Ext
	sources       map[string]Source
	backups       map[string]string // 插件 id → 能退回的上一版版本号
	updates       updateState
	official      []Official
	market        marketCache       // 插件市场目录（HIRO_HOME/plugins/market.json，market.go）
	marketErr     string            // 最近一次拉目录失败的原因（成功清空）
	findGkms      func() string     // 测试换掉找本机 GKMS 的办法（nil = gkmsHome）
	marketFetchMu sync.Mutex        // 串行化 RefreshMarket 的整个拉取和发布（不和 mu 嵌套在网络请求外面）
	busy          map[string]string // 插件 id（或 "github"、"check"）→ 正在做的事（界面上禁用按钮）
	stop          chan struct{}
	// loaded 是载入过一次了：老同意记录的补记、换目录到一半的恢复只在程序启动后第一次载入时做。
	loaded bool

	// 「管理插件」页的表单
	src       string
	repo      string
	pre       bool
	note      string
	noteBad   bool // note 是出错（画红色提示块）还是做完了（绿色）
	noteSeq   int  // 每设一次结果加一：提示条按它去重（同一次结果重画不重复弹，新操作同样的文字照样弹，#275 CodeRabbit）
	toasted   int
	confirmRm string          // 正在问「要不要连数据一起删」的插件
	confirmIn *installConfirm // 正在问「要不要覆盖已装的同 id 插件」
	tab       tabState        // 插件 tab（tab.go）
}

func (m *Manager) dir() string { return filepath.Join(m.Home, "plugins") }
func (m *Manager) now() time.Time {
	if m.Now != nil {
		return m.Now()
	}
	return time.Now()
}

func (m *Manager) fetcher() fetcher {
	f := fetcher{client: m.HTTP, goos: m.GOOS, arch: m.GOARCH}
	if f.goos == "" {
		f.goos = runtime.GOOS
	}
	if f.arch == "" {
		f.arch = runtime.GOARCH
	}
	return f
}
func (m *Manager) approvalsPath() string { return filepath.Join(m.dir(), "approved.json") }

// Load 读出已装的插件，同意过（且清单没变出同意范围）的注册进注册表；不再符合的停掉、注销；没变的不重启。
func (m *Manager) Load() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.installed, m.broken, m.blocked, m.approvals = map[string]*Manifest{}, map[string]string{}, map[string]string{}, map[string]Approval{}
	m.sources, m.updates = map[string]Source{}, updateState{}
	if m.exts == nil {
		m.exts = map[string]*Ext{}
	}
	if m.busy == nil {
		m.busy = map[string]string{}
	}
	if m.official == nil {
		m.official, _ = parseOfficial(officialJSON)
	}
	if b, err := os.ReadFile(m.approvalsPath()); err == nil {
		_ = json.Unmarshal(b, &m.approvals)
	}
	if m.approvals == nil {
		m.approvals = map[string]Approval{}
	}
	readJSON(m.sourcesPath(), &m.sources)
	readJSON(m.updatesPath(), &m.updates)
	m.loadMarketLocked()
	if m.sources == nil {
		m.sources = map[string]Source{}
	}
	first := !m.loaded
	m.loaded = true
	if first {
		// 程序启动时没有在做的装 / 更新：上次没做完留下的下载临时目录删掉，换目录到一半不见了的插件放回去
		_ = os.RemoveAll(m.stagingDir())
		if notes := m.recoverDirsLocked(); len(notes) > 0 {
			m.setNote(strings.Join(notes, ""), false)
		}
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
	}
	legacyDone := false // 老记录补上或删掉了，要写回
	for id, ap := range m.approvals {
		// 老的同意记录没有启动命令、网页面板：按现在的清单补上，不额外弹同意（插件更新设计 §6 第 5 步）。
		// 只在启动后第一次载入时补：更新、安装之后的载入再补，就等于把新版本的启动命令当成同意过的了。
		// 补不上的（acts 对不上、插件没装或清单读不出）直接删掉，要用时重新同意：留着的话，
		// 插件更新成 acts 恰好对得上、启动命令换了的版本，下次启动就会被当成同意过的补上
		if !first || !ap.legacy() {
			continue
		}
		if man := m.installed[id]; man != nil && ap.coversGrants(man) {
			full := approvalFor(man)
			full.Version, full.Tools, full.Context = ap.Version, ap.Tools, ap.Context
			m.approvals[id] = full
		} else {
			delete(m.approvals, id)
		}
		legacyDone = true
	}
	if legacyDone {
		_ = m.saveApprovals()
	}
	m.backups = map[string]string{}
	for id := range m.installed {
		eligible[id] = m.reconcileLocked(id)
		if _, v := m.findBackup(id); v != "" {
			m.backups[id] = v
		}
	}
	for id, e := range m.exts {
		if !eligible[id] {
			e.Close()
			delete(m.exts, id)
			m.Reg.Remove(id)
		}
	}
	// 清理之后再写一次：插件目录全删了（一个都没装）时上面的 reconcile 一次都不会跑，advisors.json 会留着旧项
	m.writeAdvisorsLocked()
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

// initLocked 补上还没建的表（没 Load 过就装插件时用）。
func (m *Manager) initLocked() {
	if m.installed == nil {
		m.installed = map[string]*Manifest{}
	}
	if m.broken == nil {
		m.broken = map[string]string{}
	}
	if m.blocked == nil {
		m.blocked = map[string]string{}
	}
	if m.approvals == nil {
		m.approvals = map[string]Approval{}
	}
	if m.exts == nil {
		m.exts = map[string]*Ext{}
	}
	if m.sources == nil {
		m.sources = map[string]Source{}
	}
	if m.busy == nil {
		m.busy = map[string]string{}
	}
}

func (m *Manager) reconcileLocked(id string) bool {
	on := m.reconcileOneLocked(id)
	m.writeAdvisorsLocked()
	return on
}

func (m *Manager) reconcileOneLocked(id string) bool {
	man := m.installed[id]
	m.initLocked()
	ap, approved := m.approvals[id]
	delete(m.blocked, id)
	if man != nil {
		if err := checkRequire(man.Requires.Hiro, m.AppVersion); err != nil {
			m.blocked[id] = err.Error()
			man = nil // 版本不够：不启用
		} else if why := m.marketBlockedLocked(id); why != "" {
			m.blocked[id] = "已被插件市场屏蔽：" + why
			man = nil // 被屏蔽：停用（不自动删，卡上提示卸载）
		}
	}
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
func (m *Manager) Install(src string) (*Manifest, error) { return m.install(src, false) }

// install 同 Install；dropData 时连插件数据目录一起删（覆盖别处装的同 id 插件、用户选了不留数据）。
func (m *Manager) install(src string, dropData bool) (*Manifest, error) {
	m.op.Lock()
	defer m.op.Unlock()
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
	if err := checkRequire(man.Requires.Hiro, m.AppVersion); err != nil {
		_ = os.RemoveAll(stage)
		return nil, err
	}
	if err := writePackageList(stage); err != nil {
		_ = os.RemoveAll(stage)
		return nil, err
	}
	return m.replaceWith(stage, man.ID, Source{Type: "local", Path: real}, dropData)
}

// replaceWith 把临时目录 stage 换成 plugins/<id>（装新包：同意记录清掉、要重新同意；旧的备份也删掉），记下来源。
// dropData 时把 plugin-data/<id> 也删掉（不让新装的插件接着用旧插件的数据）。调用方拿着 op。
func (m *Manager) replaceWith(stage, id string, src Source, dropData bool) (*Manifest, error) {
	dst := filepath.Join(m.dir(), id)
	man := &Manifest{ID: id}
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
	_ = m.removeBackups(id, true)
	var dataErr error
	if dropData && idRe.MatchString(id) {
		if err := os.RemoveAll(dataDir(m.Home, id)); err != nil {
			dataErr = fmt.Errorf("已安装，但旧插件的数据没删掉：%w", err)
		}
	}
	src.InstalledAt = m.now().UTC().Format(time.RFC3339)
	m.mu.Lock()
	m.initLocked()
	m.sources[id] = src
	delete(m.updates.Plugins, id)
	srcErr := m.saveSourcesLocked()
	_ = m.saveUpdatesLocked()
	m.mu.Unlock()
	m.Load()
	m.mu.Lock()
	defer m.mu.Unlock()
	got := m.installed[man.ID]
	switch {
	case got == nil:
		return nil, fmt.Errorf("装完读不到插件 %s 的清单", man.ID)
	case srcErr != nil:
		return got, fmt.Errorf("已安装，但来源记录没写上（之后查不了更新）：%w", srcErr)
	}
	return got, dataErr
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
	if reason := m.blocked[id]; reason != "" {
		return errors.New(reason)
	}
	ap := approvalFor(man)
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

// Remove 卸载，插件自己的数据（HIRO_HOME/plugin-data/<id>）留着。
func (m *Manager) Remove(id string) error { return m.Uninstall(id, false) }

// Uninstall 卸载：先删备份（不然删目录后程序被关掉，下次启动会把备份当成「换目录到一半」放回去），
// 再删目录（删不了就原样报错，列表里还在，可以再点），停掉、注销，去掉同意记录、来源记录、检查结果；
// withData 时连插件数据目录一起删。有没有局在跑由界面在点的时候看（LiveJob 只能在界面线程读）。
func (m *Manager) Uninstall(id string, withData bool) error {
	m.op.Lock()
	defer m.op.Unlock()
	m.mu.Lock()
	defer m.mu.Unlock()
	if e := m.exts[id]; e != nil {
		e.Close()
		delete(m.exts, id)
	}
	m.Reg.Remove(id)
	backupErr := m.removeBackups(id, true)
	if err := os.RemoveAll(filepath.Join(m.dir(), id)); err != nil {
		return errors.Join(fmt.Errorf("删不掉插件目录：%w", err), backupErr)
	}
	delete(m.installed, id)
	delete(m.blocked, id)
	delete(m.backups, id)
	delete(m.approvals, id)
	errs := []error{m.saveApprovals()}
	if _, ok := m.sources[id]; ok {
		delete(m.sources, id)
		errs = append(errs, m.saveSourcesLocked())
	}
	if _, ok := m.updates.Plugins[id]; ok {
		delete(m.updates.Plugins, id)
		errs = append(errs, m.saveUpdatesLocked())
	}
	errs = append(errs, backupErr)
	m.writeAdvisorsLocked()
	if withData && idRe.MatchString(id) {
		if err := os.RemoveAll(dataDir(m.Home, id)); err != nil {
			errs = append(errs, fmt.Errorf("删不掉插件数据：%w", err))
		}
	}
	return errors.Join(errs...)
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

// Close 关掉所有插件进程，停掉后台检查。
func (m *Manager) Close() {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.stop != nil {
		close(m.stop)
		m.stop = nil
	}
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

// setNote 记下一次操作的结果（出错 / 做完），页首画出来、弹一次提示条。
func (m *Manager) setNote(text string, bad bool) {
	m.note, m.noteBad = text, bad
	m.noteSeq++
}
