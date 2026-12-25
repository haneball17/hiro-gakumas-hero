package extplugin

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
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
				m.setNote(err.Error(), true)
				return
			}
			m.setNote(msg, false)
			for _, f := range ok {
				f()
			}
		}
	})
}

// Panel 是原来的「管理插件」页（官方清单 + 已安装）；插件 tab 的「已安装」栏用 installedBody。
func (m *Manager) Panel(c *ui.Context, h plugin.Host) {
	live := liveJob(h)
	anyBusy := len(m.busy) > 0 // 后台在下载时，别的会改插件目录的按钮先禁用
	ui.Text(c, "外部插件").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
	m.noteBlock(c)
	if live {
		kit.Note(c, "正在打局，打完再安装、更新、退回或卸载插件。")
	}
	if official := m.Official(); len(official) > 0 {
		kit.Section(c, "官方")
		for _, o := range official {
			m.officialCard(c, h, o)
		}
		kit.Section(c, "已安装")
	}
	m.installedBody(c, h, live, anyBusy)
}

// noteBlock 是页首的信任提示和装 / 更新 / 退回 / 卸载的结果。
func (m *Manager) noteBlock(c *ui.Context) {
	// 装第三方代码是风险最高的操作之一：这句放成页首的提示块，不再是最淡的一行灰字（11-30 critique）
	kit.Callout(c, "plugin-trust", kit.CalloutWarn, "只装信得过的插件", PluginTrustNote, false)
	// 装 / 更新 / 退回 / 卸载的结果画在页首（11-30 critique：原来在整页最底，点完「安装」看不到反应）
	if m.note != "" {
		kind, title, typ := kit.CalloutGood, "好了", "success"
		if m.noteBad {
			kind, title, typ = kit.CalloutBad, "没做成", "error"
		}
		// 点按钮的地方可能在页面下面、页首的块看不见：新结果再弹一次提示条（改后 critique P1）
		if m.toasted != m.noteSeq {
			m.toasted = m.noteSeq
			c.AddToast(ui.Toast{ID: "plugin-note", Title: "插件：" + title, Description: m.note, Type: typ, Timeout: 8 * time.Second})
		}
		kit.Callout(c, "plugin-note", kind, title, m.note, false, kit.Act{Label: "知道了", Do: func() { m.note, m.noteBad = "", false }})
	}
}

// installedBody 是已装插件的卡片、出错的插件、从 GitHub / 文件夹安装（有局在跑时会改目录的按钮都禁用：
// 点下去那一刻在界面线程上再看一次，紧接着在界面线程上换目录，中间不留空）。
func (m *Manager) installedBody(c *ui.Context, h plugin.Host, live, anyBusy bool) {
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
			ui.Text(c, id+"："+broken[id]).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
	}

	m.githubSection(c, h, live, anyBusy)

	kit.Section(c, "从文件夹安装")
	ui.Row(c).Gap(kit.S3).Children(func() {
		ui.TextInput(c, &m.src).Placeholder("插件目录路径（含 plugin.json）").FontSize(kit.FSmall).Grow(1)
		if kit.Secondary(c, "安装").Key("install-local").Disabled(strings.TrimSpace(m.src) == "" || anyBusy || live).Clicked() {
			m.startLocalInstall(h, strings.TrimSpace(m.src))
		}
	})
	m.installConfirmBox(c, h, live, anyBusy)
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
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, o.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			ui.Text(c, o.Repo).FontSize(kit.FTag).TextColor(kit.Ink3)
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
			if kit.Secondary(c, "安装").Key("official-install-" + o.ID).Disabled(busy || liveJob(h)).Clicked() {
				m.startGitHubInstall(h, o.Repo, ChannelStable, nil)
			}
		}
	})
}

func (m *Manager) pluginCard(c *ui.Context, h plugin.Host, ci cardInfo, live, anyBusy bool) {
	man := ci.man
	id := man.ID
	busy, locked := m.busy[id], anyBusy
	kit.Card(c).Key("ext-" + id).Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, man.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			ui.Text(c, man.ID+" "+man.Version).FontSize(kit.FTag).TextColor(kit.Ink3)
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
		market := ci.hasSrc && ci.src.Type == SourceMarket
		tracked := github || market // 查得了更新：能固定、能跳过
		switch {
		case market:
			kit.KV(c, "来源", "插件市场")
		case github:
			from := "GitHub " + ci.src.Repo
			if ci.src.Channel == ChannelPrerelease {
				from += " · 接收预发布版本"
			}
			kit.KV(c, "来源", from)
		case ci.hasSrc && ci.src.Type == "local":
			kit.KV(c, "来源", "本机文件夹")
		}
		if !market {
			kit.KV(c, "市场", "未上架（不是从插件市场装的）")
		}
		if tracked && ci.src.Pinned {
			kit.KV(c, "版本", "已固定在 "+man.Version+"，不提示更新")
		}
		if ci.blocked != "" {
			ui.Text(c, ci.blocked+"，所以没有启用。").FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
		if ci.checkErr != "" {
			kit.Note(c, "上次检查更新没查到："+ci.checkErr)
		}
		if ci.hasUpd && tracked && !ci.src.Pinned {
			m.updateBox(c, h, ci, live, locked)
		}
		m.decisionToggles(c, h, man, live)
		if busy != "" {
			kit.Note(c, busy)
		}
		if m.confirmRm == id {
			m.confirmRemove(c, h, man, locked || live)
			return
		}
		if ci.blocked == "" && (!ci.approved || !ci.ap.Covers(man)) {
			hiddenConsentNotes(c, man) // 同意之前说清隐藏信息和「读数压过画面」
		}
		ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
			if ci.blocked == "" && (!ci.approved || !ci.ap.Covers(man)) &&
				kit.Secondary(c, ci.approveLabel).Key("approve-"+id).Disabled(locked).Clicked() { // 卡里不用橙色主按钮：几张卡同时等同意 / 有更新时一屏会有好几个（改后 critique P1）
				if err := m.Approve(id); err != nil {
					m.setNote(err.Error(), true)
				}
			}
			if ci.backup != "" && kit.Secondary(c, "退回 "+ci.backup).Key("rollback-"+id).Disabled(live || locked).Clicked() {
				// 只换目录、不下载：就在界面线程上做，看没开局和换目录之间不留空
				if got, err := m.Rollback(id, h); err != nil {
					m.setNote(err.Error(), true)
				} else {
					m.setNote("已退回「"+got.Name+"」"+got.Version+"，之后不再提示 "+man.Version+"。", false)
				}
			}
			if tracked && ci.src.Pinned && kit.Secondary(c, "取消固定").Key("unpin-"+id).Disabled(locked).Clicked() {
				if err := m.SetPinned(id, false); err != nil {
					m.setNote(err.Error(), true)
				}
			}
			if github {
				label, next := "接收预发布版本", ChannelPrerelease
				if ci.src.Channel == ChannelPrerelease {
					label, next = "只接收正式版", ChannelStable
				}
				if kit.Secondary(c, label).Key("channel-" + id).Disabled(locked).Clicked() {
					if err := m.SetChannel(id, next); err != nil {
						m.setNote(err.Error(), true)
					}
				}
			}
			if kit.Secondary(c, "卸载").Key("remove-" + id).Disabled(locked || live).Clicked() {
				switch {
				case liveJob(h):
					m.setNote(errLiveChange.Error(), true)
				case hasData(m.Home, id) || m.StrategyKeys(id) > 0:
					m.confirmRm = id
				default:
					if err := m.Remove(id); err != nil {
						m.setNote(err.Error(), true)
					}
				}
			}
		})
	})
}

// updateBox 是卡片上「有新版本」那一块：更新说明、权限变化、更新 / 跳过 / 固定。
func (m *Manager) updateBox(c *ui.Context, h plugin.Host, ci cardInfo, live, busy bool) {
	u, man := ci.upd, ci.man
	id := man.ID
	ui.Column(c).Key("update-" + id).Gap(kit.S2).Padding(kit.S3).Radius(kit.R8).Background(kit.Surface2).Children(func() {
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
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
			ui.Text(c, u.Blocked+"，先更新初星助手再更新这个插件。").FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
		ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
			if u.Blocked == "" && kit.Secondary(c, "更新到 "+u.Version).Key("update-btn-"+id).Disabled(live || busy).Clicked() {
				m.startUpdate(h, id, u.Version, u.Tag)
			}
			if kit.Secondary(c, "跳过这个版本").Key("skip-" + id).Disabled(busy).Clicked() {
				if err := m.SkipVersion(id, u.Version); err != nil {
					m.setNote(err.Error(), true)
				}
			}
			if kit.Secondary(c, "固定在当前版本").Key("pin-" + id).Disabled(busy).Clicked() {
				if err := m.SetPinned(id, true); err != nil {
					m.setNote(err.Error(), true)
				}
			}
		})
	})
}

// startUpdate 是点了「更新」：后台下载校验，回到界面线程再看一眼有没有开局（LiveJob 只能在界面线程读），
// 没有就紧接着在界面线程上换目录（停插件、搬运行时文件、两次改名，很快），看和换之间不留空。
// tag 是卡片上展示的那一版：GitHub 上的最新版已经换了就不装，重新检查一次，让卡片换成新版本的说明。
func (m *Manager) startUpdate(h plugin.Host, id, version, tag string) {
	if m.busy == nil {
		m.busy = map[string]string{}
	}
	if liveJob(h) {
		m.setNote(ErrLiveJob.Error(), true)
		return
	}
	if m.busy[id] != "" {
		return
	}
	m.busy[id], m.note = "正在下载 "+version+"…", ""
	done := func(msg string, err error) {
		delete(m.busy, id)
		if err != nil {
			m.setNote(err.Error(), true)
		} else {
			m.setNote(msg, false)
		}
	}
	h.Go(func() func() {
		p, err := m.prepareUpdate(context.Background(), id, tag)
		var changed *errReleaseChanged
		if errors.As(err, &changed) { // 卡片上的提示换成新版本的说明
			_, _ = m.CheckUpdates(context.Background(), true)
		}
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
			got, err := m.finishUpdate(p)
			if err != nil {
				done("", err)
				return
			}
			msg := "已更新到 " + got.Version + "。"
			if _, _, on := m.State(id); !on {
				msg += "要的权限有变化，确认后再启用。"
			}
			if p.weak {
				msg += weakNote
			}
			done(msg, nil)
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
	return append(out, u.Advisors...)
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

// confirmRemove 是卸载时问一句要不要连插件数据一起删。locked 是后台在下载（拿不到 op 时界面线程会卡住）或有局在跑。
func (m *Manager) confirmRemove(c *ui.Context, h plugin.Host, man *Manifest, locked bool) {
	id := man.ID
	data, keys := hasData(m.Home, id), m.StrategyKeys(id)
	if data {
		kit.Note(c, "「"+man.Name+"」在 plugin-data/"+id+" 里存了自己的数据。要一起删掉吗？")
	}
	if keys > 0 {
		kit.Note(c, fmt.Sprintf("「%s」接管着 %d 处决策点。卸载后这些接管设置不再生效（开局用内置），要一起去掉吗？", man.Name, keys))
	}
	uninstall := func(withData, dropStrategy bool) {
		if liveJob(h) {
			m.setNote(errLiveChange.Error(), true)
			return
		}
		m.confirmRm = ""
		err := m.Uninstall(id, withData)
		if installed, _, _ := m.State(id); installed {
			// 插件目录没删掉：插件还在，接管设置也留着
			if err != nil {
				m.setNote(err.Error(), true)
			}
			return
		}
		// 插件已经卸了：数据、备份这些清理出错也照样按用户的选择去掉接管设置，最后一起报
		var problems []string
		if err != nil {
			problems = append(problems, "已卸载，但有些清理没做完："+err.Error())
		}
		if dropStrategy {
			if _, err := m.RemoveStrategyKeys(id); err != nil {
				problems = append(problems, "接管设置没去掉（"+err.Error()+"）。这些设置已经不生效，开局会用内置；"+
					"想清干净可以在设置里打开数据目录，删掉 strategy.json 里写着这个插件 id 的项")
			}
		}
		if len(problems) > 0 {
			m.setNote(strings.Join(problems, "；"), true)
		}
	}
	ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
		switch {
		case data && keys > 0:
			if kit.Secondary(c, "卸载并删除数据和设置").Key("remove-all-" + id).Disabled(locked).Clicked() {
				uninstall(true, true)
			}
			if kit.Secondary(c, "卸载，保留数据和设置").Key("remove-keep-" + id).Disabled(locked).Clicked() {
				uninstall(false, false)
			}
		case data:
			if kit.Secondary(c, "卸载并删除数据").Key("remove-data-" + id).Disabled(locked).Clicked() {
				uninstall(true, false)
			}
			if kit.Secondary(c, "卸载，保留数据").Key("remove-keep-" + id).Disabled(locked).Clicked() {
				uninstall(false, false)
			}
		default:
			if kit.Secondary(c, "卸载并去掉设置").Key("remove-strategy-" + id).Disabled(locked).Clicked() {
				uninstall(false, true)
			}
			if kit.Secondary(c, "卸载，保留设置").Key("remove-keep-" + id).Disabled(locked).Clicked() {
				uninstall(false, false)
			}
		}
		if kit.Ghost(c.Key("remove-cancel-"+id), "取消").Clicked() {
			m.confirmRm = ""
		}
	})
}

// githubSection 是「从 GitHub 安装」和「检查更新」。
func (m *Manager) githubSection(c *ui.Context, h plugin.Host, live, anyBusy bool) {
	kit.Section(c, "从 GitHub 安装")
	installing := m.busy[busyGitHub]
	ui.Row(c).Gap(kit.S3).Children(func() {
		ui.TextInput(c, &m.repo).Placeholder("owner/repo").FontSize(kit.FSmall).Grow(1)
		if kit.Secondary(c, "安装").Key("install-github").Disabled(strings.TrimSpace(m.repo) == "" || anyBusy || live).Clicked() {
			channel := ChannelStable
			if m.pre {
				channel = ChannelPrerelease
			}
			// 失败时留着填的仓库名，改一改再装
			m.startGitHubInstall(h, strings.TrimSpace(m.repo), channel, func() { m.repo = "" })
		}
	})
	ui.Row(c).Key("github-pre").Children(func() {
		ui.Checkbox(c, &m.pre, "包含预发布版本")
	})
	if installing != "" {
		kit.Note(c, installing)
	}
	checking := m.busy[busyCheck]
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		if kit.Secondary(c, "检查更新").Key("check-updates").Disabled(checking != "").Clicked() {
			m.run(h, busyCheck, "正在检查更新…", func() (string, error) {
				n, err := m.CheckUpdates(context.Background(), true)
				failed := m.CheckFailures()
				switch {
				case err != nil:
					return "", err
				case failed > 0 && n > 0:
					return fmt.Sprintf("有 %d 个插件可以更新，%d 个没查到（过一会儿自动再查）。", n, failed), nil
				case failed > 0:
					return fmt.Sprintf("%d 个插件没查到更新（过一会儿自动再查），原因写在插件卡片上。", failed), nil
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

// installConfirm 是「要不要覆盖已装的同 id 插件」在问的东西。
type installConfirm struct {
	gh      *preparedInstall // 从 GitHub 装：下载好了，在 .staging 里
	local   string           // 从文件夹装：文件夹路径
	what    string           // 新装的是什么（「GitHub me/x 的「名字」0.2.0」）
	old     *Manifest
	oldFrom string
	ok      func() // 装好以后（清掉填的仓库名之类）
}

// installedNote 是装好以后的提示。
func installedNote(man *Manifest, weak bool) string {
	s := "已安装「" + man.Name + "」" + man.Version + "，请确认权限后启用。"
	if weak {
		s += weakNote
	}
	return s
}

// sourceLabel 是来源记录写给人看的样子。
func sourceLabel(s Source) string {
	switch s.Type {
	case "github":
		return "来自 GitHub " + s.Repo
	case "local":
		return "来自本机文件夹 " + s.Path
	case SourceMarket:
		return "来自插件市场"
	}
	return "来源没有记录"
}

// dropConfirm 收起覆盖确认（GitHub 下载好的临时目录删掉）。
func (m *Manager) dropConfirm() {
	if q := m.confirmIn; q != nil && q.gh != nil {
		_ = os.RemoveAll(q.gh.stage)
	}
	m.confirmIn = nil
}

// startGitHubInstall 是点了从 GitHub「安装」：后台下载校验；回到界面线程，id 和已装的撞了就先问要不要覆盖，
// 没撞就看一眼没开局、紧接着在界面线程上换目录。
func (m *Manager) startGitHubInstall(h plugin.Host, repo, channel string, ok func()) {
	if liveJob(h) {
		m.setNote(errLiveChange.Error(), true)
		return
	}
	if m.busy == nil {
		m.busy = map[string]string{}
	}
	if m.busy[busyGitHub] != "" {
		return
	}
	m.dropConfirm()
	m.busy[busyGitHub], m.note = "正在从 GitHub 下载…", ""
	h.Go(func() func() {
		p, err := m.prepareInstall(context.Background(), repo, channel)
		return func() {
			delete(m.busy, busyGitHub)
			if err != nil {
				m.setNote(err.Error(), true)
				return
			}
			if p.replaces != nil {
				m.dropConfirm()
				m.confirmIn = &installConfirm{gh: p, what: "GitHub " + p.src.Repo + " 的「" + p.man.Name + "」" + p.man.Version,
					old: p.replaces, oldFrom: sourceLabel(p.replacesSrc), ok: ok}
				return
			}
			m.finishGitHubInstall(h, p, false, ok)
		}
	})
}

// finishGitHubInstall 在界面线程上：没开局就把下载好的插件换进去。
func (m *Manager) finishGitHubInstall(h plugin.Host, p *preparedInstall, dropData bool, ok func()) {
	if liveJob(h) {
		_ = os.RemoveAll(p.stage)
		m.setNote(errLiveChange.Error(), true)
		return
	}
	got, err := m.finishInstall(p, dropData)
	if err != nil {
		m.setNote(err.Error(), true)
		return
	}
	m.setNote(installedNote(got, p.weak), false)
	if ok != nil {
		ok()
	}
}

// startLocalInstall 是点了从文件夹「安装」：id 和已装的撞了、又不是从同一个文件夹装的（重装同一个文件夹是改插件时的常事），先问要不要覆盖。
func (m *Manager) startLocalInstall(h plugin.Host, src string) {
	if liveJob(h) {
		m.setNote(errLiveChange.Error(), true)
		return
	}
	m.dropConfirm()
	if man, err := LoadManifest(src); err == nil {
		m.mu.Lock()
		old, oldSrc := m.installed[man.ID], m.sources[man.ID]
		m.mu.Unlock()
		if old != nil && (oldSrc.Type != "local" || !samePath(oldSrc.Path, src)) {
			m.confirmIn = &installConfirm{local: src, what: "文件夹里的「" + man.Name + "」" + man.Version, old: old, oldFrom: sourceLabel(oldSrc)}
			return
		}
	}
	m.finishLocalInstall(h, src, false)
}

func (m *Manager) finishLocalInstall(h plugin.Host, src string, dropData bool) {
	if liveJob(h) {
		m.setNote(errLiveChange.Error(), true)
		return
	}
	man, err := m.install(src, dropData)
	if err != nil {
		m.setNote(err.Error(), true)
		return
	}
	m.setNote("已安装「"+man.Name+"」，请确认权限后启用。", false)
	m.src = ""
}

// samePath 是 src 解开符号链接后是不是来源记录里的那个文件夹。
func samePath(recorded, src string) bool {
	real, err := filepath.EvalSymlinks(src)
	if err != nil {
		return false
	}
	abs, err := filepath.Abs(real)
	return err == nil && abs == recorded
}

// installConfirmBox 是「要覆盖已装的同 id 插件吗」：写清被覆盖的版本和来源，插件数据留不留让用户选。
func (m *Manager) installConfirmBox(c *ui.Context, h plugin.Host, live, busy bool) {
	q := m.confirmIn
	if q == nil {
		return
	}
	id := q.old.ID
	data := hasData(m.Home, id)
	do := func(dropData bool) {
		if liveJob(h) {
			m.setNote(errLiveChange.Error(), true)
			return
		}
		m.confirmIn = nil
		if q.gh != nil {
			m.finishGitHubInstall(h, q.gh, dropData, q.ok)
		} else {
			m.finishLocalInstall(h, q.local, dropData)
		}
	}
	ui.Column(c).Key("confirm-install").Gap(kit.S2).Padding(kit.S3).Radius(kit.R8).Background(kit.Surface2).Children(func() {
		ui.Text(c, "要覆盖已装的插件吗？").FontSize(kit.FSmall).FontWeight(600).TextColor(kit.WarnInk)
		ui.Text(c, q.what+"（id 是 "+id+"）会覆盖已装的「"+q.old.Name+"」"+q.old.Version+"（"+q.oldFrom+"）："+
			"它的同意记录和备份会清掉，新装的要重新同意才启用。").FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		if data {
			kit.Note(c, "「"+q.old.Name+"」在 plugin-data/"+id+" 里存了自己的数据。留给新装的插件接着用，还是一起删掉？")
		}
		ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
			if data {
				if kit.Secondary(c, "覆盖，保留数据").Key("overwrite-keep").Disabled(live || busy).Clicked() {
					do(false)
				}
				if kit.Secondary(c, "覆盖并删除数据").Key("overwrite-drop").Disabled(live || busy).Clicked() {
					do(true)
				}
			} else if kit.Secondary(c, "覆盖安装").Key("overwrite").Disabled(live || busy).Clicked() {
				do(false)
			}
			if kit.Ghost(c.Key("overwrite-cancel"), "不装了").Clicked() {
				m.dropConfirm()
			}
		})
	})
}

// hiddenConsentNotes：点「同意」之前写明这个插件会用隐藏信息（对局单独标记、不算进正常战绩），
// 以及声明了 trust=save 的数据来源读数会压过画面。
func hiddenConsentNotes(c *ui.Context, man *Manifest) {
	if man.UsesHidden {
		kit.Note(c, "这个插件会用画面上看不到的信息（比如存档、种子）。用了它的对局会单独标记，不算进正常战绩。")
	}
	for _, a := range man.Contributes.Advisors {
		if a.Kind == "observation_source" && a.Trust == "save" {
			kit.Note(c, "它提供的读数按「存档级」处理：和画面读到的不一样时，以插件为准。")
			break
		}
	}
}
