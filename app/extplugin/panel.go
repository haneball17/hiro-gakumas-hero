package extplugin

import (
	"context"
	"fmt"
	"maps"
	"os"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 「管理插件」页：官方插件（清单不空时）、已安装的插件（来源、新版本、更新 / 跳过 / 固定 / 退回、同意 / 卸载）、
// 从 GitHub 安装、检查更新、从文件夹安装。

// cardInfo 是画一张插件卡要的东西（锁里抄一份，画的时候不拿锁）。
type cardInfo struct {
	man          *Manifest
	ap           Approval
	approved     bool
	on           bool
	approveLabel string
	src          Source
	hasSrc       bool
	upd          UpdateInfo
	hasUpd       bool
	blocked      string
	backup       string
	checkErr     string
}

// busyKey 是「从 GitHub 安装」「检查更新」这两件和插件无关的事在 busy 里的键。
const (
	busyGitHub = " github"
	busyCheck  = " check"
)

// run 在后台做一件慢事（下载、换目录），key 上标「正在…」、按钮禁用；做完回到界面线程写结果。
func (m *Manager) run(h plugin.Host, key, label string, work func() (string, error), ok ...func()) {
	if m.busy == nil {
		m.busy = map[string]string{}
	}
	if m.busy[key] != "" {
		return
	}
	m.busy[key] = label
	m.note = ""
	h.Go(func() func() {
		msg, err := work()
		return func() {
			delete(m.busy, key)
			if err != nil {
				m.note = err.Error()
				return
			}
			m.note = msg
			for _, f := range ok {
				f()
			}
		}
	})
}

// Panel 是「管理插件」页。
func (m *Manager) Panel(c *ui.Context, h plugin.Host) {
	m.mu.Lock()
	m.initLocked()
	ids := make([]string, 0, len(m.installed))
	for id := range m.installed {
		ids = append(ids, id)
	}
	m.mu.Unlock()
	sort.Strings(ids)
	if m.ShowInList != nil {
		ids = slices.DeleteFunc(ids, func(id string) bool { return !m.ShowInList(h, id) })
	}
	official := m.Official()
	live := liveJob(h)
	anyBusy := len(m.busy) > 0 // 后台在装 / 更新时，别的会改插件目录的按钮先禁用（不然界面线程会等它做完）

	ui.Text(c, "外部插件").FontSize(15).FontWeight(650).TextColor(kit.Ink)
	kit.Note(c, PluginTrustNote)

	if len(official) > 0 {
		kit.Section(c, "官方")
		for _, o := range official {
			m.officialCard(c, h, o)
		}
		kit.Section(c, "已安装")
	}
	if len(ids) == 0 {
		kit.Note(c, "尚未安装外部插件。")
	}
	for _, id := range ids {
		m.pluginCard(c, h, m.cardInfo(id), live, anyBusy)
	}
	m.mu.Lock()
	broken := maps.Clone(m.broken)
	m.mu.Unlock()
	brokenIDs := slices.Sorted(maps.Keys(broken))
	for _, id := range brokenIDs {
		if m.ShowInList == nil || m.ShowInList(h, id) {
			ui.Text(c, id+"："+broken[id]).FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
		}
	}

	m.githubSection(c, h)

	kit.Section(c, "从文件夹安装")
	ui.Row(c).Gap(8).Children(func() {
		ui.TextInput(c, &m.src).Placeholder("插件目录路径（含 plugin.json）").FontSize(kit.FSmall).Grow(1)
		if kit.Secondary(c, "安装").Key("install-local").Disabled(strings.TrimSpace(m.src) == "" || anyBusy).Clicked() {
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

func (m *Manager) cardInfo(id string) cardInfo {
	m.mu.Lock()
	defer m.mu.Unlock()
	ci := cardInfo{man: m.installed[id], on: m.exts[id] != nil, approveLabel: "同意并启用", blocked: m.blocked[id]}
	ci.ap, ci.approved = m.approvals[id]
	ci.src, ci.hasSrc = m.sources[id]
	ci.upd, ci.hasUpd = m.updates.Plugins[id]
	ci.checkErr = m.updates.Errors[id]
	ci.backup = m.backups[id]
	if m.Permit != nil {
		if _, allowed := m.Permit(id); !allowed {
			ci.approveLabel = "同意"
		}
	}
	return ci
}

func (m *Manager) officialCard(c *ui.Context, h plugin.Host, o Official) {
	m.mu.Lock()
	man := m.installed[o.ID]
	m.mu.Unlock()
	kit.Card(c).Key("official-" + o.ID).Children(func() {
		ui.Row(c).Gap(8).AlignItems(ui.Center).Children(func() {
			ui.Text(c, o.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			ui.Text(c, o.Repo).FontSize(11).TextColor(kit.Ink3)
			ui.Spacer(c)
			if man != nil {
				kit.Tag(c, "已安装 "+man.Version, kit.Good, kit.GoodT)
			}
		})
		if o.Description != "" {
			ui.Text(c, o.Description).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
		}
		if o.Maintainer != "" {
			kit.KV(c, "维护", o.Maintainer)
		}
		if man == nil {
			busy := len(m.busy) > 0
			if kit.Secondary(c, "安装").Key("official-install-" + o.ID).Disabled(busy).Clicked() {
				repo := o.Repo
				m.run(h, busyGitHub, "正在从 GitHub 下载…", func() (string, error) {
					got, err := m.InstallFromGitHub(context.Background(), repo, ChannelStable)
					if err != nil {
						return "", err
					}
					return "已安装「" + got.Name + "」" + got.Version + "，请确认权限后启用。", nil
				})
			}
		}
	})
}

func (m *Manager) pluginCard(c *ui.Context, h plugin.Host, ci cardInfo, live, anyBusy bool) {
	man := ci.man
	id := man.ID
	busy, locked := m.busy[id], anyBusy
	kit.Card(c).Key("ext-" + id).Children(func() {
		ui.Row(c).Gap(8).AlignItems(ui.Center).Children(func() {
			ui.Text(c, man.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			ui.Text(c, man.ID+" "+man.Version).FontSize(11).TextColor(kit.Ink3)
			ui.Spacer(c)
			switch {
			case ci.blocked != "":
				kit.Tag(c, "版本不够 · 未启用", kit.Bad, kit.BadT)
			case ci.on:
				kit.Tag(c, "已启用", kit.Good, kit.GoodT)
			case ci.approved && !ci.ap.Covers(man):
				kit.Tag(c, "权限已变更", kit.WarnInk, kit.WarnT)
			case ci.approved:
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
		github := ci.hasSrc && ci.src.Type == "github"
		switch {
		case github:
			from := "GitHub " + ci.src.Repo
			if ci.src.Channel == ChannelPrerelease {
				from += " · 接收预发布版本"
			}
			kit.KV(c, "来源", from)
		case ci.hasSrc && ci.src.Type == "local":
			kit.KV(c, "来源", "本机文件夹")
		}
		if github && ci.src.Pinned {
			kit.KV(c, "版本", "已固定在 "+man.Version+"，不提示更新")
		}
		if ci.blocked != "" {
			ui.Text(c, ci.blocked+"，所以没有启用。").FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
		}
		if ci.checkErr != "" && !ci.hasUpd {
			kit.Note(c, "上次检查更新没查到："+ci.checkErr)
		}
		if ci.hasUpd && github && !ci.src.Pinned {
			m.updateBox(c, h, ci, live, locked)
		}
		if busy != "" {
			kit.Note(c, busy)
		}
		if m.confirmRm == id {
			m.confirmRemove(c, man)
			return
		}
		ui.Row(c).Gap(8).Wrap().Children(func() {
			if ci.blocked == "" && (!ci.approved || !ci.ap.Covers(man)) &&
				kit.Primary(c, ci.approveLabel).Key("approve-"+id).Disabled(locked).Clicked() {
				if err := m.Approve(id); err != nil {
					m.note = err.Error()
				}
			}
			if ci.backup != "" && kit.Secondary(c, "退回 "+ci.backup).Key("rollback-"+id).Disabled(live || locked).Clicked() {
				m.run(h, id, "正在退回 "+ci.backup+"…", func() (string, error) {
					got, err := m.Rollback(id, nil) // 按钮在打局时禁用；LiveJob 不能在后台读
					if err != nil {
						return "", err
					}
					return "已退回「" + got.Name + "」" + got.Version + "，之后不再提示 " + man.Version + "。", nil
				})
			}
			if github && ci.src.Pinned && kit.Secondary(c, "取消固定").Key("unpin-"+id).Disabled(locked).Clicked() {
				if err := m.SetPinned(id, false); err != nil {
					m.note = err.Error()
				}
			}
			if github {
				label, next := "接收预发布版本", ChannelPrerelease
				if ci.src.Channel == ChannelPrerelease {
					label, next = "只接收正式版", ChannelStable
				}
				if kit.Secondary(c, label).Key("channel-" + id).Disabled(locked).Clicked() {
					if err := m.SetChannel(id, next); err != nil {
						m.note = err.Error()
					}
				}
			}
			if kit.Secondary(c, "卸载").Key("remove-" + id).Disabled(locked).Clicked() {
				if hasData(m.Home, id) {
					m.confirmRm = id
				} else if err := m.Remove(id); err != nil {
					m.note = err.Error()
				}
			}
		})
		if live && (ci.backup != "" || ci.hasUpd) {
			kit.Note(c, ErrLiveJob.Error()+"。")
		}
	})
}

// updateBox 是卡片上「有新版本」那一块：更新说明、权限变化、更新 / 跳过 / 固定。
func (m *Manager) updateBox(c *ui.Context, h plugin.Host, ci cardInfo, live, busy bool) {
	u, man := ci.upd, ci.man
	id := man.ID
	ui.Column(c).Key("update-" + id).Gap(6).Padding(10).Radius(kit.R8).Background(kit.Surface2).Children(func() {
		ui.Row(c).Gap(6).AlignItems(ui.Center).Children(func() {
			kit.Tag(c, "有新版本 "+u.Version, kit.WarnInk, kit.BrandT)
			if u.Prerelease {
				kit.Tag(c, "预发布", kit.Ink3, kit.CardBg)
			}
		})
		if notes := shortNotes(u.Notes, 600); notes != "" {
			ui.Text(c, notes).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap().Selectable()
		}
		for _, line := range permChanges(u) {
			ui.Text(c, line).FontSize(kit.FNote).TextColor(kit.WarnInk).Wrap()
		}
		if u.Reapprove {
			kit.Note(c, "要的权限有变化，更新后先不启用，等你重新同意。")
		}
		if u.Blocked != "" {
			ui.Text(c, u.Blocked+"，先更新初星助手再更新这个插件。").FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
		}
		ui.Row(c).Gap(8).Wrap().Children(func() {
			if u.Blocked == "" && kit.Primary(c, "更新到 "+u.Version).Key("update-btn-"+id).Disabled(live || busy).Clicked() {
				m.startUpdate(h, id, u.Version)
			}
			if kit.Secondary(c, "跳过这个版本").Key("skip-" + id).Disabled(busy).Clicked() {
				if err := m.SkipVersion(id, u.Version); err != nil {
					m.note = err.Error()
				}
			}
			if kit.Secondary(c, "固定在当前版本").Key("pin-" + id).Disabled(busy).Clicked() {
				if err := m.SetPinned(id, true); err != nil {
					m.note = err.Error()
				}
			}
		})
	})
}

// startUpdate 是点了「更新」：后台下载校验，回到界面线程再看一眼有没有开局（LiveJob 只能在界面线程读），
// 没有就到后台换目录。
func (m *Manager) startUpdate(h plugin.Host, id, version string) {
	if m.busy == nil {
		m.busy = map[string]string{}
	}
	if liveJob(h) {
		m.note = ErrLiveJob.Error()
		return
	}
	if m.busy[id] != "" {
		return
	}
	m.busy[id], m.note = "正在下载 "+version+"…", ""
	done := func(msg string, err error) {
		delete(m.busy, id)
		if err != nil {
			m.note = err.Error()
		} else {
			m.note = msg
		}
	}
	h.Go(func() func() {
		p, err := m.prepareUpdate(context.Background(), id)
		return func() {
			if err != nil {
				done("", err)
				return
			}
			if liveJob(h) {
				m.discardUpdate(p)
				done("", ErrLiveJob)
				return
			}
			m.busy[id] = "正在换成 " + version + "…"
			h.Go(func() func() {
				got, err := m.finishUpdate(p)
				return func() {
					if err != nil {
						done("", err)
						return
					}
					if _, _, on := m.State(id); !on {
						done("已更新到 "+got.Version+"。要的权限有变化，确认后再启用。", nil)
						return
					}
					done("已更新到 "+got.Version+"。", nil)
				}
			})
		}
	})
}

// permChanges 是新版本相对同意过的权限变了什么（一行一条）。
func permChanges(u UpdateInfo) []string {
	var out []string
	if len(u.AddActs) > 0 {
		out = append(out, "新增游戏操作："+strings.Join(u.AddActs, "、"))
	}
	if len(u.DropActs) > 0 {
		out = append(out, "不再用的游戏操作："+strings.Join(u.DropActs, "、"))
	}
	if u.NewTools {
		out = append(out, "新开给 AI 用的工具")
	}
	if u.NewContext {
		out = append(out, "新开对话上下文")
	}
	if u.NewCommand {
		out = append(out, "换了启动命令")
	}
	if u.NewWeb {
		out = append(out, "换了网页面板")
	}
	return out
}

// shortNotes 是更新说明（Release 正文，当纯文字画），太长截断。
func shortNotes(s string, limit int) string {
	s = strings.TrimSpace(strings.ReplaceAll(s, "\r\n", "\n"))
	r := []rune(s)
	if len(r) > limit {
		return strings.TrimSpace(string(r[:limit])) + "…"
	}
	return s
}

func hasData(home, id string) bool {
	entries, err := os.ReadDir(dataDir(home, id))
	return err == nil && len(entries) > 0
}

// confirmRemove 是卸载时问一句要不要连插件数据一起删。
func (m *Manager) confirmRemove(c *ui.Context, man *Manifest) {
	id := man.ID
	kit.Note(c, "「"+man.Name+"」在 plugin-data/"+id+" 里存了自己的数据。要一起删掉吗？")
	ui.Row(c).Gap(8).Wrap().Children(func() {
		if kit.Secondary(c, "卸载并删除数据").Key("remove-data-" + id).Clicked() {
			m.confirmRm = ""
			if err := m.Uninstall(id, true); err != nil {
				m.note = err.Error()
			}
		}
		if kit.Secondary(c, "卸载，保留数据").Key("remove-keep-" + id).Clicked() {
			m.confirmRm = ""
			if err := m.Uninstall(id, false); err != nil {
				m.note = err.Error()
			}
		}
		if kit.Ghost(c, "取消").Key("remove-cancel-" + id).Clicked() {
			m.confirmRm = ""
		}
	})
}

// githubSection 是「从 GitHub 安装」和「检查更新」。
func (m *Manager) githubSection(c *ui.Context, h plugin.Host) {
	kit.Section(c, "从 GitHub 安装")
	installing := m.busy[busyGitHub]
	ui.Row(c).Gap(8).Children(func() {
		ui.TextInput(c, &m.repo).Placeholder("owner/repo").FontSize(kit.FSmall).Grow(1)
		if kit.Secondary(c, "安装").Key("install-github").Disabled(strings.TrimSpace(m.repo) == "" || installing != "").Clicked() {
			repo, channel := strings.TrimSpace(m.repo), ChannelStable
			if m.pre {
				channel = ChannelPrerelease
			}
			m.run(h, busyGitHub, "正在从 GitHub 下载…", func() (string, error) {
				got, err := m.InstallFromGitHub(context.Background(), repo, channel)
				if err != nil {
					return "", err
				}
				return "已安装「" + got.Name + "」" + got.Version + "，请确认权限后启用。", nil
			}, func() { m.repo = "" }) // 失败时留着填的仓库名，改一改再装
		}
	})
	ui.Row(c).Key("github-pre").Children(func() {
		ui.Checkbox(c, &m.pre, "包含预发布版本")
	})
	if installing != "" {
		kit.Note(c, installing)
	}
	checking := m.busy[busyCheck]
	ui.Row(c).Gap(10).AlignItems(ui.Center).Children(func() {
		if kit.Secondary(c, "检查更新").Key("check-updates").Disabled(checking != "").Clicked() {
			m.run(h, busyCheck, "正在检查更新…", func() (string, error) {
				n, err := m.CheckUpdates(context.Background(), true)
				switch {
				case err != nil:
					return "", err
				case n == 0:
					return "从 GitHub 装的插件都是最新版。", nil
				}
				return fmt.Sprintf("有 %d 个插件可以更新。", n), nil
			})
		}
		at := m.CheckedAt()
		switch {
		case checking != "":
			kit.Note(c, checking)
		case at.IsZero():
			kit.Note(c, "还没检查过更新（每天自动查一次，只查从 GitHub 装的）")
		default:
			kit.Note(c, "上次检查："+at.In(time.Local).Format("01-02 15:04"))
		}
	})
}
