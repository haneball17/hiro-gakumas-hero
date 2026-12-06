package settings

// 程序更新（版本体系 P3 的最小版，11-29 用户要「在应用里更新」）：mygo 的签名自动更新换界面本身，
// 重启后自动接着「更新运行环境」，把 Python 程序换成同版本的 —— 一次点击两样都换好。
// 设计：docs/ryugi/specs/2026-11-29-desktop-update-design.md。

import (
	"context"
	"fmt"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// AppRelease 是检查到的新版本。
type AppRelease struct {
	Version string
	Notes   string // Markdown（CHANGELOG 里这个版本那一节）
}

// AppUpdater 是界面本身的更新（main 里接 mygo.Updater）。
type AppUpdater interface {
	// Enabled：这个包能不能自己更新（带了更新公钥的正式构建、装的位置写得进去）。
	Enabled() bool
	// Version 是现在跑的界面版本。
	Version() string
	// Check 查有没有新版；beta 时也看测试版（预发布）。没有新版返回 nil。
	Check(ctx context.Context, beta bool) (*AppRelease, error)
	// Install 下载、验签名、换掉自己（上一次 Check 到的那个版本）；progress 可能为 nil。
	Install(ctx context.Context, progress func(done, total int64)) error
	// Relaunch 关掉（后台服务一起关）再打开新版。
	Relaunch()
}

// RuntimeInfo 是 Python 程序（HIRO_HOME/src）是哪来的：发布版的标签，或本机换进去的代码。
type RuntimeInfo struct {
	Source string // tag / local / main / ""（没记）
	Ref    string // desktop-v0.1.1-rc.14 / 分支名
	Commit string
}

// UpdateCheckDelay 是打开后多久自动查一次新版（不和启动抢网络）；测试里调成 0。
var UpdateCheckDelay = 8 * time.Second

type updState struct {
	checked  bool // 这次打开已经自动查过
	checking bool
	at       time.Time
	found    *AppRelease
	err      string
	upToDate bool
	// 下载 / 安装
	installing bool
	done       int64
	total      int64
	installErr string
	// ready：新版已经下载装好，但下载期间开了任务，没重启（重启会停掉任务；#224 评审第 2 条）
	ready bool
}

// versionLine 是「界面 0.1.1-rc.14 · 程序 0.1.1-rc.14」这一行；本机换的代码写分支和提交。
func (s *S) versionLine(c *ui.Context) {
	app := ""
	if s.d.AppUpdate != nil {
		app = s.d.AppUpdate.Version()
	}
	prog := ""
	if s.d.Runtime != nil {
		r := s.d.Runtime()
		switch r.Source {
		case "tag":
			prog = trimTag(r.Ref)
		case "local":
			prog = "本机代码"
			if r.Ref != "" {
				prog += "（" + r.Ref
				if len(r.Commit) >= 7 {
					prog += " · " + r.Commit[:7]
				}
				prog += "）"
			}
		case "":
		default:
			prog = r.Source
			if r.Ref != "" {
				prog += " · " + r.Ref
			}
		}
	}
	if app == "" && prog == "" {
		return
	}
	text := "界面 " + app
	if prog != "" {
		text += " · 程序 " + prog
	}
	ui.Text(c, text).FontSize(kit.FSmall).TextColor(kit.Ink2).Selectable()
}

func trimTag(ref string) string {
	const p = "desktop-v"
	if len(ref) > len(p) && ref[:len(p)] == p {
		return ref[len(p):]
	}
	return ref
}

// updateSection 是设置页的「版本与更新」。
func (s *S) updateSection(c *ui.Context, h plugin.Host) {
	s.versionLine(c)
	u := s.d.AppUpdate
	if u == nil { // 原来这里什么都不画，标题下面一片空，像页面坏了（11-30 critique）
		kit.Note(c, "这是本机开发构建：没有发布版本号，也不能在这里自动更新。")
		return
	}
	if !u.Enabled() {
		kit.Note(c, "这个包不能自己更新（本机构建的开发包，或者装的位置写不进去）。新版到 GitHub 的 Release 页下载，装好后在下面点「更新运行环境」。")
		return
	}
	st := s.d.Settings()
	beta := st.BetaUpdates
	ui.Checkbox(c, &beta, "接收测试版（rc）")
	if beta != st.BetaUpdates {
		st.BetaUpdates = beta
		_ = s.d.Save(st, "")
		s.upd.found, s.upd.upToDate, s.upd.err = nil, false, "" // 换了通道：上次的结果不算
	}
	kit.Note(c, "测试版更新更快，可能不够稳定；不勾选则只接收正式版。")
	switch {
	case s.upd.installing:
		ui.Text(c, installProgress(s.upd.done, s.upd.total)).FontSize(kit.FSmall).TextColor(kit.Ink2)
	case s.upd.ready:
		s.readyBlock(c, h)
	case s.upd.found != nil:
		s.foundBlock(c, h)
	case s.upd.checking:
		ui.Text(c, "正在检查更新…").FontSize(kit.FSmall).TextColor(kit.Ink2)
	case s.upd.err != "":
		ui.Text(c, "检查失败："+s.upd.err).FontSize(kit.FSmall).TextColor(kit.BadInk).Wrap()
	case s.upd.upToDate:
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(kit.GoodInk)
			ui.Text(c, "已是最新版本（"+s.upd.at.Format("15:04")+" 查的）").FontSize(kit.FSmall).TextColor(kit.Ink)
		})
	}
	if s.upd.installErr != "" {
		ui.Text(c, "更新失败："+s.upd.installErr+"（当前版本不受影响）").FontSize(kit.FSmall).TextColor(kit.BadInk).Wrap()
	}
	if s.upd.found == nil && !s.upd.installing && !s.upd.ready {
		if kit.Secondary(c, "检查更新").Key("check-update").Disabled(s.upd.checking).Clicked() {
			s.checkUpdate(h)
		}
	}
}

func installProgress(done, total int64) string {
	if total <= 0 {
		return "正在下载新版本…"
	}
	return fmt.Sprintf("正在下载新版本… %d%%（%.1f / %.1f MB）", done*100/total, float64(done)/1e6, float64(total)/1e6)
}

func (s *S) foundBlock(c *ui.Context, h plugin.Host) {
	f := s.upd.found
	ui.Column(c).Gap(kit.S3).Padding(kit.S4, kit.S4).Radius(kit.R12).Background(kit.WarnT).Border(kit.Hair, kit.Warn).Children(func() {
		ui.Text(c, "有新版本 "+f.Version).FontSize(kit.FBody).FontWeight(650).TextColor(kit.WarnInk)
		if f.Notes != "" {
			ui.Text(c, f.Notes).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap().MaxLines(12).Ellipsis("…")
		}
		kit.Note(c, "更新时会重启初星助手，重启后自动把运行环境更新到同一版本。")
		busy := h.LiveJob() != "" || h.Pending()
		if kit.Primary(c, "下载并重启").Key("install-update").Disabled(busy).Clicked() {
			s.installUpdate(h)
		}
		if busy {
			kit.Note(c, "任务运行中，结束后再更新（更新会重启并停止任务）。")
		}
	})
}

// readyBlock：新版装好了、等重启（下载期间开了任务）。任务结束后点「现在重启」；不点的话关掉助手、下次打开也是新版。
func (s *S) readyBlock(c *ui.Context, h plugin.Host) {
	ui.Column(c).Gap(kit.S3).Padding(kit.S4, kit.S4).Radius(kit.R12).Background(kit.WarnT).Border(kit.Hair, kit.Warn).Children(func() {
		v := ""
		if s.upd.found != nil {
			v = " " + s.upd.found.Version
		}
		ui.Text(c, "新版"+v+" 已下载好，重启后生效").FontSize(kit.FBody).FontWeight(650).TextColor(kit.WarnInk)
		busy := h.LiveJob() != "" || h.Pending()
		if kit.Primary(c, "现在重启").Key("relaunch-update").Disabled(busy).Clicked() && s.d.AppUpdate != nil {
			s.d.AppUpdate.Relaunch()
		}
		if busy {
			kit.Note(c, "任务运行中：结束后再点「现在重启」；也可以等任务结束后关掉初星助手，下次打开就是新版。")
		}
	})
}

// checkUpdate 在后台查一次新版本。
func (s *S) checkUpdate(h plugin.Host) {
	u := s.d.AppUpdate
	if u == nil || !u.Enabled() || s.upd.checking || s.upd.installing {
		return
	}
	s.upd.checking, s.upd.err, s.upd.upToDate = true, "", false
	beta := s.d.Settings().BetaUpdates
	h.Go(func() func() {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		rel, err := u.Check(ctx, beta)
		return func() {
			s.upd.checking, s.upd.at = false, h.Now()
			if s.d.Settings().BetaUpdates != beta { // 检查途中改了「接收测试版」：这次结果不算，按新的再查（#224 评审第 10 条）
				s.checkUpdate(h)
				return
			}
			switch {
			case err != nil:
				s.upd.err = err.Error()
			case rel == nil:
				s.upd.upToDate, s.upd.found = true, nil
			default:
				s.upd.found = rel
			}
		}
	})
}

// installUpdate 下载、换掉界面，记下「重启后接着更新运行环境」，再重启。
func (s *S) installUpdate(h plugin.Host) {
	u := s.d.AppUpdate
	if u == nil || s.upd.installing || h.LiveJob() != "" || h.Pending() {
		return
	}
	s.upd.installing, s.upd.installErr, s.upd.done, s.upd.total = true, "", 0, 0
	h.Go(func() func() {
		err := u.Install(context.Background(), func(done, total int64) {
			h.Go(func() func() { return func() { s.upd.done, s.upd.total = done, total } })
		})
		return func() {
			s.upd.installing = false
			if err != nil {
				s.upd.installErr = err.Error()
				return
			}
			if s.d.MarkRuntimeUpgrade != nil {
				s.d.MarkRuntimeUpgrade()
			}
			if h.LiveJob() != "" || h.Pending() { // 下载期间开了任务：不重启（会停掉任务），等玩家点「现在重启」
				s.upd.ready = true
				return
			}
			u.Relaunch()
		}
	})
}

// autoCheck：打开后过一会儿自动查一次新版（侧栏底部每帧调；这次打开只查一次）。
func (s *S) autoCheck(h plugin.Host) {
	if s.upd.checked || s.d.AppUpdate == nil || !s.d.AppUpdate.Enabled() {
		return
	}
	if s.opened.IsZero() {
		s.opened = h.Now()
	}
	if h.Now().Sub(s.opened) < UpdateCheckDelay {
		return
	}
	s.upd.checked = true
	s.checkUpdate(h)
}

// updateFooter 是侧栏底部那行「有新版本 x（点击更新）」（查到了才有）。
func (s *S) updateFooter(c *ui.Context, h plugin.Host) {
	s.autoCheck(h)
	if s.upd.found == nil {
		return
	}
	text := "有新版本 " + s.upd.found.Version + "（点击更新）"
	if kit.RowButton(c, "update-available", text, false).Padding(kit.S0, 0).Children(func() {
		ui.Icon(c, kit.IcArrowUp).FontSize(kit.IconS).TextColor(kit.BrandInk)
		ui.Text(c, text).FontSize(kit.FNote).FontWeight(600).TextColor(kit.WarnInk).MaxLines(1).Ellipsis("…")
	}).Clicked() {
		s.lastRoute = ""               // 设置页已开着、路由还是 env 但被切到别的标签时，也要切回「运行环境」（#224 评审）
		h.OpenPanel("settings", "env") // 「版本与更新」在「运行环境」标签页
	}
}

// resumeRuntimeUpgrade：界面刚自己更新过（重启前记了标记），运行环境又和界面不一致（或者是本机换进去的代码），
// 就自动接着「更新运行环境」。
func (s *S) resumeRuntimeUpgrade(h plugin.Host) {
	if s.d.TakeRuntimeUpgrade == nil || s.boot == nil || s.booting || s.d.BootUpgrade == nil {
		return
	}
	if h.LiveJob() != "" || h.Pending() {
		return // 标记留着，任务结束后下次 Recheck 再接着
	}
	local := s.d.Runtime != nil && s.d.Runtime().Source == "local" // 本机代码：换回和新界面同版本的发布版
	if !s.d.TakeRuntimeUpgrade() {
		return
	}
	// 标记一律取走：用不上的（运行环境本来就同版本）留着，以后换了本机代码会被它悄悄换回发布版（#224 评审第 3 条）
	if s.boot.Behind == "" && !local {
		return
	}
	s.upgradeEnv(h)
}
