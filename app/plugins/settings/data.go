package settings

// 设置 → 运行环境里的「游戏数据」一块（P2 游戏数据更新，设计稿第 6 节）：当前版本、检查更新、按表更新的进度和结果。
// 初星助手启动后在后台查一次（hiro data check --cached，一天最多真查一次），打开运行环境页时也查；只提示，不自动下载。

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

// dataVersion 是一个游戏数据版本（hiro data status / check 里的 current、latest）。
type dataVersion struct {
	Commit      string `json:"commit"`
	Short       string `json:"short"`
	CommittedAt string `json:"committed_at"`
	Updatable   bool   `json:"updatable"`
}

func (v dataVersion) label() string {
	if v.Short == "" && v.Commit == "" {
		return "未安装"
	}
	s := v.Short
	if s == "" && len(v.Commit) >= 7 {
		s = v.Commit[:7]
	}
	if len(v.CommittedAt) >= 10 {
		s += "（" + v.CommittedAt[:10] + "）"
	}
	return s
}

type dataBlock struct {
	Code    string `json:"code"`
	Message string `json:"message"`
	Hint    string `json:"hint"`
}

// dataCheck 是 hiro data check 的结果。
type dataCheck struct {
	Current dataVersion `json:"current"`
	Latest  dataVersion `json:"latest"`
	Plan    *struct {
		Mode          string `json:"mode"`
		DownloadBytes int64  `json:"download_bytes"`
		ChangedCount  int    `json:"changed_count"`
		TotalTables   int    `json:"total_tables"`
	} `json:"plan"`
	UpdateAvailable bool       `json:"update_available"`
	CanUpdate       bool       `json:"can_update"`
	Blocked         *dataBlock `json:"blocked"`
}

type dataState struct {
	check    *dataCheck
	checking bool
	checkErr string
	updating bool
	lines    []string
	done     string
	failed   string
	auto     bool // 启动后的那次检查发过了
	seen     bool // 这次打开运行环境页查过了
}

// dataProgress 是 hiro data update 的一行进度。
type dataProgress struct {
	Event string `json:"event"`
	Text  string `json:"text"`
}

// autoCheckData 是启动后在后台查一次（侧栏底部第一次画、环境装好时调）；一天内查过就用上次的结果。
func (s *S) autoCheckData(h plugin.Host) {
	if s.data.auto || !s.bootKnown || s.boot == nil || !s.boot.Ready {
		return
	}
	s.data.auto = true
	s.checkData(h, true)
}

func (s *S) checkData(h plugin.Host, cached bool) {
	if s.data.checking || s.data.updating {
		return
	}
	s.data.checking = true
	args := []string{"data", "check"}
	if cached {
		args = append(args, "--cached")
	}
	h.Go(func() func() {
		var d dataCheck
		err := h.Call(context.Background(), args).Decode(&d)
		return func() {
			s.data.checking = false
			if err != nil {
				if !cached { // 启动时那次查不到（没网）不打扰，打开设置页时再说
					s.data.checkErr = errText(err)
				}
				return
			}
			s.data.check, s.data.checkErr = &d, ""
		}
	})
}

func errText(err error) string {
	var ce *hiroapi.CliError
	if !errors.As(err, &ce) {
		return err.Error()
	}
	if ce.Hint != "" {
		return ce.Message + "（" + ce.Hint + "）"
	}
	return ce.Message
}

func (s *S) updateData(h plugin.Host) {
	s.data.updating = true
	s.data.lines, s.data.done, s.data.failed = nil, "", ""
	h.Go(func() func() {
		onLine := func(line string) {
			var p dataProgress
			if json.Unmarshal([]byte(line), &p) != nil || p.Event != "progress" || p.Text == "" {
				return
			}
			h.Go(func() func() { return func() { s.data.lines = append(s.data.lines, p.Text) } })
		}
		var r hiroapi.Result
		if s.d.DataUpdate != nil {
			r = s.d.DataUpdate(context.Background(), onLine)
		} else {
			r = h.Call(context.Background(), []string{"data", "update"})
		}
		return func() {
			s.data.updating = false
			var res struct {
				Updated bool   `json:"updated"`
				Short   string `json:"short"`
				Message string `json:"message"`
			}
			if err := r.Decode(&res); err != nil {
				s.data.failed = errText(err)
				return
			}
			if !res.Updated {
				s.data.done = "已经是最新的游戏数据"
			} else {
				s.data.done = "已更新到 " + res.Short
				common.Shared.Reset() // 界面的资料库名字 / 小图缓存清掉重读
			}
			s.data.check = nil
			s.checkData(h, false)
		}
	})
}

func mb(n int64) string {
	return fmt.Sprintf("%.1f MB", float64(n)/(1<<20))
}

// dataSection 画「游戏数据」一块。
func (s *S) dataSection(c *ui.Context, h plugin.Host) {
	if !s.data.seen {
		s.data.seen = true
		s.checkData(h, false)
	}
	d := &s.data
	cur := "读取中…"
	if d.check != nil {
		cur = d.check.Current.label()
	}
	if d.check != nil && d.check.Current.Short == "" && d.check.Current.Commit == "" && !d.updating {
		// 没装：写后果和下一步（11-30 critique：只写「未安装」，没说缺了会怎样）
		kit.Callout(c, "data-missing", kit.CalloutWarn, "游戏数据还没装", "资料库、编成方案和考试模拟都要用它。"+d.check.missingNext(d.checkErr), false)
	}
	ui.Row(c).Key("data-row").Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Text(c, "游戏数据："+cur).FontSize(kit.FSmall).TextColor(kit.Ink)
		label := "检查数据更新" // 和上面「版本与更新」的「检查更新」分开（同一页两个同名按钮分不清）
		if d.checking {
			label = "检查中…"
		}
		if kit.Secondary(c, label).Key("data-check").Disabled(d.checking || d.updating).Clicked() {
			d.done, d.failed = "", ""
			s.checkData(h, false)
		}
	})
	switch {
	case d.updating:
		lines := d.lines
		if len(lines) == 0 {
			lines = []string{"准备更新…"}
		}
		ui.Text(c, strings.Join(lines[max(0, len(lines)-6):], "\n")).Font(kit.Mono).FontSize(kit.FTag).TextColor(kit.Ink2).Padding(kit.S3).Radius(kit.R8).Background(kit.Surface2).Wrap()
		kit.Primary(c, "更新中…").Key("data-update").Disabled(true)
		return
	case d.failed != "":
		ui.Text(c, "更新失败："+d.failed).FontSize(kit.FSmall).TextColor(kit.BadInk).Wrap()
		kit.Note(c, "当前游戏数据照常可用，可稍后重试。")
	case d.done != "":
		ui.Text(c, d.done).FontSize(kit.FSmall).TextColor(kit.GoodInk).Wrap()
	}
	if d.checkErr != "" {
		ui.Text(c, "检查失败："+d.checkErr).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		return
	}
	ck := d.check
	if ck == nil || !ck.UpdateAvailable {
		return
	}
	line := "有新数据：" + ck.Latest.label()
	if ck.Plan != nil {
		if ck.Plan.Mode == "full" {
			line += " · 整库下载，约 " + mb(ck.Plan.DownloadBytes)
		} else {
			line += fmt.Sprintf(" · 改了 %d 张表，约 %s", ck.Plan.ChangedCount, mb(ck.Plan.DownloadBytes))
		}
	}
	ui.Text(c, line).FontSize(kit.FSmall).TextColor(kit.WarnInk).Wrap()
	if b := ck.Blocked; b != nil && b.Code != "job_running" {
		// 要新版程序 / 开发环境：不给「更新」，写原因
		ui.Text(c, b.Message).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		return
	}
	// 打局状态按宿主现在看到的算（检查时记下的「正在打局」可能已经过时）；真正更新时 hiro 还会再查一次
	live := h.LiveJob() != "" || h.Pending()
	// 「检查更新」在途时也不能点：否则更新完的补查被跳过，旧的检查结果回来后会和「已更新到」同时显示（#230 评审）
	if kit.Primary(c, "更新").Key("data-update").Disabled(live || d.checking).Clicked() && !live && !d.checking {
		s.updateData(h)
	}
	if live {
		kit.Note(c, "正在打局，打完再更新")
	}
}

// missingNext 是没装游戏数据时的下一步（#267 审查：原来一律写「点检查数据更新下载」，其实还要再点「更新」，装不了时也没有「更新」）。
func (ck *dataCheck) missingNext(checkErr string) string {
	switch {
	case checkErr != "": // 检查失败时下面没有「更新」（#267 复审 / CodeRabbit）
		return "检查没成功，点下面的「检查数据更新」重试。"
	case ck.UpdateAvailable && ck.Blocked != nil && ck.Blocked.Code != "job_running":
		return "现在这里装不了，原因写在下面。"
	case ck.UpdateAvailable:
		return "点下面的「更新」下载。"
	}
	return "点下面的「检查数据更新」，查到后再点「更新」下载。"
}

// footerWorthy 是侧栏底部该不该提示：有新数据、而且现在能更新或打完局就能更新。
// 要新程序、开发环境这类在这里更新不了的不提示（点进去也没有「更新」，提示一直清不掉）。
func (ck *dataCheck) footerWorthy() bool {
	if ck == nil || !ck.UpdateAvailable {
		return false
	}
	return ck.CanUpdate || (ck.Blocked != nil && ck.Blocked.Code == "job_running")
}

// dataFooter 是侧栏底部的一行提示：有新的游戏数据（而且能更新）时出现，点了打开运行环境页。
func (s *S) dataFooter(c *ui.Context, h plugin.Host) {
	s.autoCheckData(h)
	ck := s.data.check
	if !ck.footerWorthy() || s.data.updating {
		return
	}
	text := "有新的游戏数据"
	if kit.RowButton(c, "data-new", text, false).Padding(kit.S0, 0).Children(func() {
		ui.Box(c).Size(7, 7).Radius(4).Background(kit.Brand)
		ui.Text(c, text).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
	}).Clicked() {
		s.tab = 3
		h.OpenPanel("settings", "env")
	}
}
