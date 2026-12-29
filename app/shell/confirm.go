package shell

import (
	"fmt"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 确认卡（§6.2，方向 B）：等待中的卡画在对话里；点「开始」才 confirm，「先不」cancel。
// 确认只能从这里发起：agent 和插件都没有调 confirm 的路径。

func pendingOf(card plugin.Card) (hiroapi.Pending, bool) {
	m, _ := card["pending"].(map[string]any)
	return hiroapi.PendingFromMap(m)
}

type examCheck struct {
	blocked bool
	text    string
	warn    bool
}

// waiting 是这张卡是不是还在等确认（没点过、没过期）。
func (a *App) waiting(card plugin.Card) bool {
	if t, _ := card["type"].(string); t != "confirm" {
		return false
	}
	if s, _ := card["status"].(string); s != "waiting" {
		return false
	}
	p, ok := pendingOf(card)
	if !ok {
		return false
	}
	if p.ExpiresAt > 0 && float64(a.d.Now().Unix()) >= p.ExpiresAt {
		return false
	}
	return true
}

// latestWaiting 是当前对话里最新一张在等的确认卡和它所在的消息。
func (a *App) latestWaiting() (*Message, plugin.Card) {
	if a.cur == nil {
		return nil, nil
	}
	for i := len(a.cur.Messages) - 1; i >= 0; i-- {
		m := a.cur.Messages[i]
		for j := len(m.Cards) - 1; j >= 0; j-- {
			if a.waiting(m.Cards[j]) {
				return m, m.Cards[j]
			}
		}
	}
	return nil, nil
}

// resolve 执行「开始」或「先不」，返回这次是否发起了请求。同一张卡同时只发一次。
func (a *App) resolve(m *Message, card plugin.Card, action string) bool {
	p, ok := pendingOf(card)
	if !ok || !a.waiting(card) {
		return false
	}
	if check, _ := card["examCheck"].(examCheck); action == "confirm" && check.blocked {
		return false
	}
	if fix, _ := card["analysisFix"].(bool); fix && action == "confirm" && a.live != "" {
		// 出错分析的修复卡不进全局锁（12-07），玩家可能在别的任务跑着时点它：确认是一次性的、服务会因为忙拒绝，卡就废了。
		// 这时不发，卡照旧等着，写一句为什么（#424 CodeRabbit）
		card["message"] = "有任务在跑：等它结束再点「开始」，这张修复卡还留着"
		a.toasts = append(a.toasts, ui.Toast{Title: "有任务在跑，修复先不开始", Description: "等当前任务结束再点「开始」，这张修复卡还留着。",
			Type: "info", Timeout: 8 * time.Second})
		return false
	}
	if a.ui.resolving == nil {
		a.ui.resolving = map[string]bool{}
	}
	if a.ui.resolving[p.ID] {
		return false
	}
	a.ui.resolving[p.ID] = true
	if a.ui.resolvingAct == nil {
		a.ui.resolvingAct = map[string]string{}
	}
	a.ui.resolvingAct[p.ID] = action
	t, call := a.threadOf(m), a.d.Call
	a.d.Run.Go(func() func() {
		r := call(a.ctx, []string{action, p.ID})
		return func() {
			delete(a.ui.resolving, p.ID)
			delete(a.ui.resolvingAct, p.ID)
			switch {
			case !r.OK:
				card["status"] = "failed"
				if r.Error != nil {
					card["message"] = r.Error.Message
				}
				if t == a.pages && action == "confirm" && len(batchOf(card)) < 2 {
					// 页面上没有对话可看：确认框关了，用提示条说没开始成、为什么（CodeRabbit #138；合并卡的第 1 项失败下面会说）
					why := "运行出错"
					if r.Error != nil && r.Error.Message != "" {
						why = r.Error.Message
					}
					summary, _ := pendingMap(card["pending"])["summary"].(string)
					a.toasts = append(a.toasts, ui.Toast{Title: "启动失败：" + summary, Description: why + "。请调整后重试。",
						Type: "error", Timeout: 15 * time.Second})
				}
				if action == "confirm" {
					a.batchFirstFailed(t, card) // 合并卡第 1 项就没开起来：退掉其余、告诉用户（CodeRabbit #79）
				}
			case action == "cancel":
				card["status"] = "cancelled"
				a.afterBatchResolved(card, action, "")
			default:
				card["status"] = "confirmed"
				jobID := ""
				for _, c := range CardsFor(r) {
					if c["type"] == "run" {
						m.Cards = append(m.Cards, c)
						a.onJobStarted(c)
						jobID, _ = c["jobId"].(string)
					}
				}
				a.noteAutoFix(card, jobID)
				a.afterBatchResolved(card, action, jobID)
			}
			a.save(t)
		}
	})
	return true
}

// keyOnEmptyInput 处理输入框空时的 Enter / Esc：作用于最新等待的确认卡。返回是否用掉了这个键。
func (a *App) keyOnEmptyInput(key ui.Key) bool {
	m, card := a.latestWaiting()
	if card == nil {
		return false
	}
	// 只认初星助手自己回的、已经出现 1 秒以上的那张：插件随时能塞新卡进来，不能让用户按到一张没看见的
	if from, _ := card["from"].(string); from != "" {
		return false
	}
	if a.d.Now().UnixMilli()-m.At < 1000 {
		return false
	}
	switch key {
	case ui.KeyEnter:
		a.resolve(m, card, "confirm")
		return true
	case ui.KeyEscape:
		a.resolve(m, card, "cancel")
		return true
	}
	return false
}

func (a *App) confirmCard(c *ui.Context, m *Message, card plugin.Card) {
	p, _ := pendingOf(card)
	items := batchOf(card)
	e, ok := a.reg.Explain(a, p)
	if len(items) > 1 {
		e, ok = plugin.Explained{Title: fmt.Sprintf("待执行 %d 项任务", len(items)), Subtitle: "按顺序执行，任一项中断则停止后续",
			Cost: "按序操作游戏"}, true
	}
	if !ok {
		// 解读不了：只用 CLI 给的一句话，不显示命令名（11-25 review）
		e = plugin.Explained{Title: p.Summary, Cost: "需操作游戏"}
	}
	if from, _ := card["from"].(string); from != "" {
		src := "来自插件「" + from + "」"
		if e.Subtitle != "" {
			src += " · " + e.Subtitle
		}
		e.Subtitle = src
	}
	busy := a.ui.resolving[p.ID]
	check, _ := card["examCheck"].(examCheck)
	frame := ui.Column(c).MaxWidth(560).Radius(kit.R20).Background(kit.CardBg).Clip()
	if a.ui.inModal { // 页面上的确认框：弹窗本身就是框，卡不再描边、加阴影（卡里套卡，11-30 critique）
		frame = frame.Radius(kit.R16).Background(ui.Transparent)
	} else {
		frame = frame.Border(1, kit.Warn).Shadow(0, 8, 28, 0, kit.ShadowWarm)
	}
	frame.Children(func() {
		ui.Row(c).Gap(kit.S4).Padding(kit.S5).AlignItems(ui.Center).Gradient(kit.ConfirmHeadFrom, kit.ConfirmHeadTo, 90).Children(func() {
			if e.Art != "" {
				kit.Thumb(c, e.Art, 72, 72, 14)
			} else { // 没有卡面：放一个图标占位，不留空的渐变带（11-30 critique P1-3）
				ui.Column(c).Size(48, 48).Radius(kit.R12).Background(kit.CardBg).Center().Shrink(0).Children(func() {
					ui.Icon(c, kit.IcSparkles).FontSize(kit.IconL).TextColor(kit.BrandInk)
				})
			}
			ui.Column(c).Gap(kit.S1).Shrink(1).Children(func() {
				ui.Text(c, e.Title).FontSize(kit.FHead).FontWeight(700).TextColor(kit.Ink).Wrap()
				if e.Subtitle != "" {
					ui.Text(c, e.Subtitle).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
				}
				if msg, _ := card["message"].(string); msg != "" { // 点了没开始的原因（有任务在跑时的修复卡，#424）
					ui.Text(c, msg).FontSize(kit.FSmall).TextColor(kit.WarnInk).Wrap()
				}
				ui.Row(c).Gap(kit.S2).Padding(kit.S1, 0, 0, 0).AlignItems(ui.Center).Children(func() {
					kit.AttrTag(c, e.Attr)
					ui.Text(c, "待确认").FontSize(kit.FLabel).FontWeight(600).TextColor(kit.WarnInk).Padding(kit.S0, kit.S3).Radius(99).Background(kit.WarnT)
					if left := expiresIn(a.d.Now(), p.ExpiresAt); left != "" { // 还剩多久过期（11-30 critique P1-4：原来到点悄悄变成「已过期」）
						ink := kit.Ink2
						if p.ExpiresAt-float64(a.d.Now().Unix()) <= 60 {
							ink = kit.WarnInk
						}
						ui.Text(c, left).FontSize(kit.FNote).TextColor(kit.InkOf(ink))
					}
				})
			})
		})
		ui.Column(c).Gap(kit.S3).Padding(kit.S4).Children(func() {
			for _, r := range e.Rows {
				kit.KV(c, r[0], r[1])
			}
			if a.d.AfterRun != nil {
				if after := a.d.AfterRun(); after != "" {
					kit.KV(c, "结束后", after)
				}
			}
			if len(e.Thumbs) > 0 {
				ui.Row(c).Gap(kit.S2).Padding(kit.S0, 0, kit.S0, kit.S9).Children(func() {
					for _, th := range e.Thumbs {
						kit.Thumb(c, th, 34, 34, 7)
					}
				})
			}
			for gi, g := range e.Groups {
				explainGroup(c, fmt.Sprintf("%s-g%d", p.ID, gi), g)
			}
			if len(items) > 1 {
				a.batchItems(c, card, items)
			}
			if check.text != "" {
				if check.warn {
					kit.Callout(c, "exam-check-"+p.ID, kit.CalloutWarn, "", check.text, false)
				} else {
					kit.Note(c, check.text)
				}
			}
			if note := a.confirmNote(); note != "" { // 提醒，不挡（确认流程不变）
				kit.Callout(c, "confirm-note-"+p.ID, kit.CalloutWarn, "", note, false)
			}
			ui.Box(c).Height(kit.S1)
			ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Wrap().Children(func() {
				// 代价行是这张卡最想让人看到的一句（PRODUCT.md 原则 2）：盾牌 + 深一档的字（11-30 critique P1-3）
				ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Shrink(1).Basis(200).Grow(1).Children(func() {
					ui.Icon(c, kit.IcShield).FontSize(kit.IconM).TextColor(kit.GoodInk).Shrink(0)
					ui.Text(c, e.Cost).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap().Shrink(1)
				})
				ui.Row(c).Gap(kit.S1).AlignItems(ui.Center).Children(func() { // 键位紧贴它管的按钮
					cancelLabel := "取消"
					if busy && a.ui.resolvingAct[p.ID] == "cancel" {
						cancelLabel = "正在取消…"
					}
					if kit.Secondary(c, cancelLabel).Key("cancel-" + p.ID).Label("取消").Disabled(busy).Clicked() {
						a.resolve(m, card, "cancel")
					}
					kit.Kbd(c, "Esc")
				})
				ui.Row(c).Gap(kit.S1).AlignItems(ui.Center).Children(func() {
					start := "确认开始"
					if len(items) > 1 {
						start = "全部执行"
					}
					label := start
					if busy && a.ui.resolvingAct[p.ID] == "confirm" { // 点了确认以后写在干什么（11-30 critique P1-4）；点的是取消就不写（#277 审查）
						label = "正在开始…"
					}
					disabled := busy || check.blocked
					if kit.PrimaryOff(c, label, disabled).Key("confirm-"+p.ID).Label(start).Clicked() && !disabled {
						a.resolve(m, card, "confirm")
					}
					if !a.ui.inModal {
						kit.Kbd(c, "↵")
					}
				})
			})
		})
	})
}

// expiresIn 是「还剩 8 分钟」（没有过期时间、已经过期时为空）。
func expiresIn(now time.Time, at float64) string {
	if at <= 0 {
		return ""
	}
	left := at - float64(now.Unix())
	switch {
	case left <= 0 || left > 30*60: // 过期了，或者还远（确认一般 10 分钟过期；远的写出来没用）
		return ""
	case left < 60:
		return "不到 1 分钟后过期"
	}
	return fmt.Sprintf("还剩 %d 分钟", int(left/60))
}

// confirmNote 是确认卡上的提醒：游戏没连上时说一声（不挡，确认流程不变；11-30 critique P1-4）。
func (a *App) confirmNote() string {
	for _, ch := range a.reg.Checks(a) {
		// 检测中、还不知道（没有修复动作）时不提醒：「好像没连上（正在检测…）」自相矛盾（#277 审查）
		if ch.Name == "游戏" && !ch.OK && !ch.Option && !ch.Busy && ch.Fix != "" {
			if ch.Fix != "检测连接" { // N259：连上了、差权限（辅助功能 / 管理员），照写原因，别叫人去检测连接
				return "游戏连接还差一步：" + strings.TrimSuffix(ch.Value, "。") + "。可以先到「设置 → 游戏与账号」处理，再确认。"
			}
			return "游戏还没连上。先在左下角检测连接，连上了再确认。"
		}
	}
	return ""
}

// explainGroup 是确认卡卡身里的一组：画法在 kit.Tiles（和对话里的编成方案卡共用）。
func explainGroup(c *ui.Context, key string, g plugin.ExplainGroup) {
	items := make([]kit.Tile, len(g.Items))
	for i, it := range g.Items {
		items[i] = kit.Tile{Thumb: it.Thumb, Tag: it.Tag, Name: it.Name, Note: it.Note, Tip: it.Tip}
	}
	kit.Tiles(c, key, g.Title, items)
}

// noteAutoFix：出错自动分析给的修复卡、按权限档自动开始的（含合并卡里排队开始的后几项），记下它开的任务；
// 这个任务再出错时，那一轮分析的修复卡等玩家点（防无人值守地循环修复）。
func (a *App) noteAutoFix(card plugin.Card, jobID string) {
	if card["analysisFix"] != true || card["auto"] == nil || jobID == "" {
		return
	}
	if a.autoFixJobs == nil {
		a.autoFixJobs = map[string]bool{}
	}
	a.autoFixJobs[jobID] = true
	// 也记在卡上（卡随对话存盘）：桌面程序重开后内存里的记录没了，靠它认出来（#383 复审 M1）
	jobs, _ := card["autoFixJobs"].([]any)
	card["autoFixJobs"] = append(jobs, jobID)
}

// isAutoFixJob：jobID 是不是出错自动分析的修复卡按权限档自动开始的任务（内存记录，或存盘的确认卡上记着）。
func (a *App) isAutoFixJob(jobID string) bool {
	if jobID == "" {
		return false
	}
	if a.autoFixJobs[jobID] {
		return true
	}
	for _, th := range a.threads {
		for _, m := range th.Messages {
			for _, c := range m.Cards {
				jobs, _ := c["autoFixJobs"].([]any)
				for _, j := range jobs {
					if j == jobID {
						return true
					}
				}
			}
		}
	}
	return false
}
