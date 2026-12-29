package shell

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/start"
)

func newPagesApp(call *fakeCall, reg *plugin.Registry) (*App, *SyncRunner) {
	if reg == nil {
		reg = viewReg()
	}
	run := &SyncRunner{}
	a := New(Deps{Call: call.Call, Threads: newMem(), Run: run, Home: "/tmp/hiro-test", Now: func() time.Time { return fixedNow },
		OpenIn: func() string { return "" }}, reg)
	return a, run
}

// 11-26：缺省进页面模式（首页），侧栏是各页 + 「问 AI」；对话界面原样保留，点「问 AI」进去、「回到页面」回来。
func TestPagesModeIsDefaultAndSwitchesToChat(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	if a.Mode() != ModePages {
		t.Fatalf("缺省模式 %q", a.Mode())
	}
	tt := ui.NewTester(a.View, 1280, 800)
	for _, s := range []string{"首页", "开局", "资料库", "AI 助手", WelcomeTitle} {
		if !tt.HasText(s) {
			t.Errorf("页面模式没有 %q：%q", s, tt.Texts())
		}
	}
	if tt.HasText("新对话") {
		t.Errorf("页面模式不该有对话列表：%q", tt.Texts())
	}
	if err := tt.Click("AI 助手"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if a.Mode() != ModeChat || !tt.HasText("新对话") || !tt.HasText("返回面板") {
		t.Fatalf("点「AI 助手」没进对话界面：%s %q", a.Mode(), tt.Texts())
	}
	if err := tt.Click("返回面板"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if a.Mode() != ModePages {
		t.Errorf("没回到页面：%s", a.Mode())
	}
}

func TestOpenInChatStartsInChat(t *testing.T) {
	run := &SyncRunner{}
	a := New(Deps{Call: (&fakeCall{}).Call, Threads: newMem(), Run: run, Now: func() time.Time { return fixedNow },
		OpenIn: func() string { return ModeChat }}, viewReg())
	if a.Mode() != ModeChat {
		t.Errorf("设置成问 AI 时打开就是对话：%s", a.Mode())
	}
}

func TestPagesNavOpensPluginPage(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	if err := tt.Click("资料库"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("资料库面板") {
		t.Errorf("没画资料库：%q", tt.Texts())
	}
	// 插件 OpenPanel 在页面模式里是切页
	a.OpenPanel("start", "x")
	tt.Frame()
	if !tt.HasText("开局面板x") || a.ui.panelOpen {
		t.Errorf("OpenPanel 没切页：%q", tt.Texts())
	}
}

// 页面上「发起」：不写对话，弹出确认框；点「开始」才 confirm，任务开起来后切到游戏运行现状。
func TestPagesRunArgsConfirmsInModal(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{
		"run start daily": pendingResult("p1", "领日常奖励"),
		"confirm p1":      ok(`{"job":{"id":"j1"}}`),
	}}
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "cockpit", Name: "游戏运行现状", Panel: func(c *ui.Context, _ plugin.Host, route string) { ui.Text(c, "现状"+route) }})
	a, run := newPagesApp(call, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	tt.Frame()
	if len(a.Threads()) != 0 {
		t.Errorf("页面模式不该写进对话：%d 个对话", len(a.Threads()))
	}
	if !tt.HasText("领日常奖励") || !tt.HasText("确认开始") {
		t.Fatalf("没弹确认框：%q", tt.Texts())
	}
	if call.called("confirm") {
		t.Fatal("没点就 confirm 了")
	}
	if err := tt.Click("确认开始"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if !call.called("confirm p1") {
		t.Fatal("点了开始没 confirm")
	}
	if a.ui.pagePlugin != "cockpit" || a.ui.pageRoute != "job:j1" {
		t.Errorf("开起来后没切到运行状态：%s %s", a.ui.pagePlugin, a.ui.pageRoute)
	}
	if m, c := a.pageWaiting(); c != nil {
		t.Errorf("确认过还在等：%+v %+v", m, c)
	}
}

func TestPagesModalDismissCancels(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{"run start daily": pendingResult("p2", "领日常奖励")}}
	a, run := newPagesApp(call, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	tt.Frame()
	if err := tt.Click("取消"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	if !call.called("cancel p2") {
		t.Error("点「先不」没 cancel")
	}
}

// 出错变成提示条（页面模式没有对话）。
func TestPagesErrorBecomesToast(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{"run start daily": {Error: &hiroapi.CliError{Code: "busy", Message: "已经有任务在跑"}}}}
	a, run := newPagesApp(call, nil)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	if len(a.toasts) != 1 || !strings.Contains(a.toasts[0].Title, "已经有任务在跑") || a.toasts[0].Type != "error" {
		t.Errorf("提示条 %+v", a.toasts)
	}
}

// 任务结束：页面上开的、对话里开的都出提示条（两边都显示）。
func TestJobEndToastsInBothModes(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	a.pages.Messages = append(a.pages.Messages, &Message{ID: "m1", Role: "agent", Cards: []plugin.Card{{"type": "run", "jobId": "j1"}}})
	v := a.Job("j1")
	v.Job = &plugin.Job{ID: "j1", Kind: "daily", Summary: "领日常奖励"}
	v.State = "done"
	a.notify("j1", "running", v)
	if len(a.toasts) != 1 || !strings.Contains(a.toasts[0].Title, "领日常奖励") {
		t.Fatalf("页面上开的局结束没提示：%+v", a.toasts)
	}
	a.toasts = nil
	a.SetMode(ModeChat)
	th := a.NewThread()
	th.Messages = append(th.Messages, &Message{ID: "m2", Role: "agent", Cards: []plugin.Card{{"type": "run", "jobId": "j2"}}})
	v2 := a.Job("j2")
	v2.Job = &plugin.Job{ID: "j2", Kind: "scan-idols", Summary: "扫描偶像卡"}
	v2.State = "failed"
	a.notify("j2", "running", v2)
	if len(a.toasts) != 1 || a.toasts[0].Action != "重试" {
		t.Errorf("对话里开的局出错也要提示条（带再试一次）：%+v", a.toasts)
	}
	if n := len(th.Messages); n != 2 {
		t.Errorf("对话里照样有通知：%d 条", n)
	}
}

func TestHomeActionsUsePageThenRun(t *testing.T) {
	ran := ""
	reg := &plugin.Registry{}
	reg.Add(&plugin.Plugin{ID: "start", Name: "开局",
		Starters: func(plugin.Host) []plugin.Starter {
			return []plugin.Starter{
				{Label: "用广再打一把初", Say: "帮我用广打一把初", Page: func(plugin.Host) { ran = "replay" }},
				{Label: "选个偶像开一局", Say: "/开局"},
				{Label: "领日常奖励", Run: func(plugin.Host) { ran = "daily" }},
			}
		},
		Chips: []plugin.Chip{{Label: "领日常奖励", Run: func(plugin.Host) {}}, {Label: "接着打", Run: func(plugin.Host) { ran = "resume" }}}})
	a, _ := newPagesApp(&fakeCall{}, reg)
	acts := a.HomeActions()
	var labels []string
	for _, x := range acts {
		labels = append(labels, x.Label)
	}
	if strings.Join(labels, "|") != "用广再打一把初|领日常奖励|接着打" {
		t.Fatalf("首页按钮 %q", labels)
	}
	acts[0].Run(a)
	if ran != "replay" {
		t.Errorf("再打一把走 Page：%q", ran)
	}
}

// CodeRabbit #138：页面上点「开始」失败（确认框关了），提示条写出原因。
func TestPagesConfirmFailureToasts(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{
		"run start daily": pendingResult("p3", "领日常奖励"),
		"confirm p3":      {Error: &hiroapi.CliError{Code: "busy", Message: "已经有任务在跑"}},
	}}
	a, run := newPagesApp(call, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	tt.Frame()
	if err := tt.Click("确认开始"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	if len(a.toasts) != 1 || !strings.Contains(a.toasts[0].Title, "启动失败") || !strings.Contains(a.toasts[0].Description, "已经有任务在跑") {
		t.Errorf("提示条 %+v", a.toasts)
	}
}

// 扫描做完的「下一步」按钮在页面模式里变成提示条上的按钮，点了去问 AI。
func TestNextCardBecomesToastAction(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	a.toastFor("扫描都做完了", []plugin.Card{{"type": "next", "label": "打一把初", "say": "打一把初"}})
	if len(a.toasts) != 1 || a.toasts[0].Action != "打一把初" {
		t.Fatalf("提示条 %+v", a.toasts)
	}
	a.toasts[0].OnAction()
	if a.Mode() != ModeChat {
		t.Error("点了应该去问 AI")
	}
}

// CodeRabbit #138：页面上合并确认的批次记在页面记录里，任务结束时也要看得到后面还有排队。
func TestQueuedAfterSeesPagesRecord(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	a.pages.Messages = append(a.pages.Messages, &Message{ID: "m1", Role: "agent",
		Cards: []plugin.Card{{"type": "confirm", "queueJob": "j1", "queue": []any{"scan-idols"}}}})
	if !a.queuedAfter("j1") {
		t.Error("页面记录里的排队没看到")
	}
	if a.queuedAfter("j2") {
		t.Error("别的任务不算")
	}
}

// CodeRabbit #197：页面模式下按 ⌘N 进对话界面的新对话。
func TestCmdNInPagesOpensChat(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	tt.Frame()
	tt.Key(ui.Cmd, ui.KeyN)
	tt.Frame()
	if a.Mode() != ModeChat || !tt.HasText("新对话") {
		t.Errorf("⌘N 没进对话：%s %q", a.Mode(), tt.Texts())
	}
}

// CodeRabbit #198：页面上发起、还没确认时切到问 AI，确认框照样弹出来（不用回页面才能点）。
func TestPageConfirmShownInChatMode(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{"run start daily": pendingResult("p9", "领日常奖励")}}
	a, run := newPagesApp(call, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	a.SetMode(ModeChat)
	tt.Frame()
	if !tt.HasText("取消") || !tt.HasText("确认开始") {
		t.Errorf("问 AI 里看不到页面的确认框：%q", tt.Texts())
	}
}

// CodeRabbit #198：页面上开的局不算「对话里开的」，对话界面的后台任务照样列出来；通知照样找得到页面记录。
func TestPageJobIsNotChatJob(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{}, nil)
	a.pages.Messages = append(a.pages.Messages, &Message{ID: "m1", Role: "agent", Cards: []plugin.Card{{"type": "run", "jobId": "j1"}}})
	if a.ChatJob("j1") {
		t.Error("页面上开的局不该算对话里的")
	}
	if a.ownerThread("j1") != a.pages {
		t.Error("通知找不到页面记录")
	}
}

// #138 review：页面确认框不接回车（缺省焦点在「先不」，回车其实是取消；焦点不在按钮上时又会确认插件刚塞来的卡），也不显示「↵」。
func TestPageConfirmIgnoresEnter(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{"run start daily": pendingResult("p3", "领日常奖励")}}
	a, run := newPagesApp(call, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	tt.Frame()
	if tt.HasText("↵") {
		t.Error("页面确认框不该显示「↵」")
	}
	tt.Key(0, ui.KeyEnter)
	run.Drain()
	tt.Frame()
	if call.called("confirm") {
		t.Fatal("回车不该确认")
	}
}

// #138 review：弹框出来前连点了两下，处理掉最新那张后，更早那张不再重新弹出来（一并取消）。
func TestPageConfirmCancelsStaleCards(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{
		"run start daily": pendingResult("p4", "领日常奖励"),
		"cancel p4":       ok(`{}`),
		"cancel p5":       ok(`{}`),
	}}
	a, run := newPagesApp(call, nil)
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	call.resp["run start daily"] = pendingResult("p5", "领日常奖励")
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	tt.Frame()
	if err := tt.Click("取消"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	run.Drain()
	tt.Frame()
	if !call.called("cancel p5") || !call.called("cancel p4") {
		t.Fatalf("两张都该取消：%v", call.calls)
	}
	if _, c := a.pageWaiting(); c != nil {
		t.Errorf("旧卡又弹出来了：%+v", c)
	}
}

func TestPendingSeesWaitingCards(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{"run start daily": pendingResult("p6", "领日常奖励")}}
	a, run := newPagesApp(call, nil)
	if a.Pending() {
		t.Fatal("还没有确认卡")
	}
	a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
	run.Drain()
	if !a.Pending() {
		t.Error("页面上有确认卡在等，Pending 应为真")
	}
}

func TestPageStartPreviewShowsCardUntilExamCheckFinishes(t *testing.T) {
	for _, tc := range []struct {
		name, warning                     string
		interrupt, cancel, expire, cached bool
		automatic, revoke                 bool
	}{
		{name: "ready"},
		{name: "warning", warning: "考试出牌只能用规则打"},
		{name: "interrupted", interrupt: true, automatic: true},
		{name: "cancel", cancel: true, automatic: true},
		{name: "expired", expire: true, automatic: true},
		{name: "auto_after_check", automatic: true},
		{name: "auto_cached", automatic: true, cached: true},
		{name: "auto_permission_revoked", automatic: true, revoke: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			call := &fakeCall{resp: map[string]hiroapi.Result{
				"cancel p1":  ok(`{"cancelled":true}`),
				"confirm p1": ok(`{"job":{"id":"j1","kind":"hajime"}}`),
			}}
			a, run := newPagesApp(call, nil)
			permission, now := PermRead, fixedNow
			if tc.automatic {
				permission = PermAll
			}
			a.d.Permission = func() string { return permission }
			a.d.Now = func() time.Time { return now }
			tt := ui.NewTester(a.View, 1280, 800)
			a.d.PreviewStart = func(_ context.Context, _ []string, opened func(hiroapi.Pending)) hiroapi.Result {
				p := hiroapi.Pending{ID: "p1", Command: "run start", Summary: "开局 · 初", Access: "all",
					Args: map[string]any{"kind": "hajime"}, ExpiresAt: float64(fixedNow.Add(time.Minute).Unix())}
				ready := hiroapi.Result{OK: true, Pending: &p, Data: []byte(fmt.Sprintf(`{"exam_warning":%q}`, tc.warning))}
				if tc.cached {
					return ready
				}
				opened(p)
				run.Drain()
				tt.Frame()
				if !tt.HasText("正在检查考试出牌算法…") || !tt.HasText("确认开始") {
					t.Fatalf("检查完成前没有画出确认卡：%q", tt.Texts())
				}
				m, card := a.pageWaiting()
				a.resolve(m, card, "confirm")
				run.Drain()
				if call.called("confirm p1") {
					t.Fatal("检查尚未完成就发出了 confirm")
				}
				if tc.cancel {
					if err := tt.Click("取消"); err != nil {
						t.Fatal(err)
					}
					run.Drain()
				}
				if tc.interrupt {
					return hiroapi.Result{}
				}
				if tc.revoke {
					permission = PermRead
				}
				if tc.expire {
					now = now.Add(time.Minute)
				}
				return ready
			}
			a.RunArgs("开局 · 初", []string{"run", "start", "hajime"})
			run.Drain()
			tt.Frame()
			if tc.cancel {
				if !call.called("cancel p1") || call.called("confirm p1") || a.Pending() {
					t.Fatal("取消后检查结果不应重新打开卡片")
				}
				return
			}
			if tc.interrupt {
				if !tt.HasText("考试出牌算法检查未完成，请取消后重试。") {
					t.Fatal("检查中断没有提示")
				}
				m, card := a.pageWaiting()
				a.resolve(m, card, "confirm")
				run.Drain()
				if call.called("confirm p1") {
					t.Fatal("检查中断后不应放行")
				}
				return
			}
			if tc.expire {
				if call.called("confirm p1") || a.Pending() {
					t.Fatal("过期后不能自动开始或重新显示确认")
				}
				return
			}
			if tc.automatic && !tc.revoke {
				confirmed := 0
				for _, args := range call.calls {
					if strings.Join(args, " ") == "confirm p1" {
						confirmed++
					}
				}
				if confirmed != 1 || a.Pending() {
					t.Fatalf("全自动应只确认一次：%v", call.calls)
				}
				last := a.pages.Messages[len(a.pages.Messages)-1]
				if len(last.Cards) != 2 || last.Cards[0]["auto"] != PermAll || last.Cards[1]["jobId"] != "j1" {
					t.Fatalf("任务应记在原确认卡的消息中：%v", last.Cards)
				}
				return
			}
			if call.called("confirm p1") {
				t.Fatal("当前权限要求手动确认")
			}
			if tc.warning != "" && !tt.HasText(tc.warning) {
				t.Fatal("确认前未显示算法降级警告")
			}
			if err := tt.Click("确认开始"); err != nil {
				t.Fatal(err)
			}
			run.Drain()
			if !call.called("confirm p1") {
				t.Fatal("检查返回后应能确认原任务")
			}
		})
	}
}

// 页面模式里插件页画在主区：PanelSession 也要有编号（扩展插件靠它判断「面板开着」才画），换页换编号，回首页为 0。
func TestPanelSessionInPagesMode(t *testing.T) {
	a, _ := newPagesApp(&fakeCall{resp: map[string]hiroapiResult{}}, nil)
	if a.PanelSession() != 0 {
		t.Fatal("首页不该有面板编号")
	}
	a.OpenPanel("settings", "")
	s1 := a.PanelSession()
	if s1 == 0 || a.PanelSession() != s1 {
		t.Fatalf("显示插件页时应有稳定的编号：%d", s1)
	}
	a.OpenPanel("settings", "station")
	if s2 := a.PanelSession(); s2 == 0 || s2 == s1 {
		t.Errorf("换页应换编号：%d → %d", s1, s2)
	}
	s2 := a.PanelSession()
	a.ui.pagePlugin, a.ui.pageRoute = "", ""
	if a.PanelSession() != 0 {
		t.Error("回首页应为 0")
	}
	a.OpenPanel("settings", "station") // 插件页 → 首页 → 同一页：算重新打开（CodeRabbit #85）
	if s3 := a.PanelSession(); s3 == 0 || s3 == s2 {
		t.Errorf("回首页后再进同一页应换编号：%d → %d", s2, s3)
	}
}

// G5（11-28）：程序和界面版本不一致时首页顶部给一句话和「去设置更新」；一致（Notice 返回空）时不画。
func TestHomeNoticeShowsAndGoesToSettings(t *testing.T) {
	run := &SyncRunner{}
	notice := "程序还是 0.1.1-rc.9 版，界面已经是 0.1.1 版"
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "settings", Name: "设置", Panel: func(c *ui.Context, _ plugin.Host, _ string) { ui.Text(c, "设置面板") }})
	a := New(Deps{Call: (&fakeCall{}).Call, Threads: newMem(), Run: run, Now: func() time.Time { return fixedNow },
		OpenIn: func() string { return "" }, Notice: func() string { return notice }}, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	if !tt.HasText(notice) || !tt.HasText("去设置更新") {
		t.Fatalf("首页没有版本不一致的提示：%q", tt.Texts())
	}
	if err := tt.Click("去设置更新"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if a.ui.pagePlugin != "settings" || !tt.HasText("设置面板") {
		t.Errorf("没切到设置页：%q %q", a.ui.pagePlugin, tt.Texts())
	}
	notice = ""
	a.ui.pagePlugin = ""
	tt.Frame()
	if tt.HasText("去设置更新") {
		t.Errorf("版本一致后还在提示：%q", tt.Texts())
	}
}

// #248 复审：插件的 Overlay（首页弹窗）画在确认框下面——两个同时开着时，点的是确认框，不会被插件弹窗挡住。
func TestPluginOverlayUnderConfirm(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapiResult{
		"run start daily": pendingResult("p1", "领日常奖励"),
		"confirm p1":      ok(`{"job":{"id":"j1"}}`),
	}}
	reg := viewReg()
	open, hit := true, 0
	reg.Add(&plugin.Plugin{ID: "overlay", Overlay: func(c *ui.Context, _ plugin.Host) {
		if !open {
			return
		}
		ui.Modal(c, &open, func() { // 铺满整个窗口的插件弹窗：要是画在确认框上面，点哪儿都落到它
			if ui.ButtonBase(c).Key("overlay-cover").Label("插件弹窗").Size(1280, 800).Children(func() {
				ui.Text(c, "插件弹窗")
			}).Clicked() {
				hit++
			}
		})
	}})
	for _, chat := range []bool{false, true} {
		open, hit = true, 0
		call.calls = nil
		a, run := newPagesApp(call, reg)
		tt := ui.NewTester(a.View, 1280, 800)
		tt.Frame()
		a.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
		run.Drain()
		if chat { // 页面上发起、切到问 AI：确认框照样弹（CodeRabbit #198），也要在插件弹窗上面
			a.SetMode(ModeChat)
		}
		tt.Frame()
		if !tt.HasText("插件弹窗") || !tt.HasText("确认开始") {
			t.Fatalf("chat=%v 两个都要画出来：%q", chat, tt.Texts())
		}
		if err := tt.Click("确认开始"); err != nil {
			t.Fatalf("chat=%v %v；%q", chat, err, tt.Texts())
		}
		run.Drain()
		tt.Frame()
		if !call.called("confirm p1") || hit != 0 {
			t.Errorf("chat=%v 确认框要在插件弹窗上面：confirm=%v 插件弹窗被点 %d 次", chat, call.called("confirm p1"), hit)
		}
	}
}

// 插件的 ActionBar 钉在页面底部：内容再长（要滚好几屏），主按钮也在窗口里；对话右侧面板同样钉在底部（11-30 改后 critique）。
func TestActionBarPinnedBelowScroll(t *testing.T) {
	clicked := 0
	reg := &plugin.Registry{}
	reg.Add(&plugin.Plugin{ID: "long", Name: "很长的页",
		Panel: func(c *ui.Context, _ plugin.Host, _ string) {
			for i := 0; i < 80; i++ {
				ui.Text(c, fmt.Sprintf("第 %d 行", i))
			}
		},
		ActionBar: func(c *ui.Context, _ plugin.Host, _ string) {
			if kit.Primary(c, "钉住的开始").Clicked() {
				clicked++
			}
		}})
	a, _ := newPagesApp(&fakeCall{}, reg)
	a.OpenPanel("long", "")
	for _, sz := range [][2]int{{1280, 800}, {960, 640}} {
		tt := ui.NewTester(a.View, sz[0], sz[1])
		tt.Frame()
		r, ok := tt.Find("钉住的开始")
		if !ok || r.Y+r.H > float32(sz[1]) {
			t.Errorf("%v 页面模式：主按钮要在窗口里：%v", sz, r)
		}
		if last, ok := tt.Find("第 79 行"); ok && last.Y < float32(sz[1]) {
			t.Errorf("内容要够长才测得出钉底：%v", last)
		}
	}
	tt := ui.NewTester(a.View, 960, 640)
	if err := plugintest.ClickButton(tt, "钉住的开始"); err != nil {
		t.Fatal(err)
	}
	if clicked != 1 {
		t.Errorf("钉住的按钮要能点：%d", clicked)
	}
	a.SetMode(ModeChat)
	a.OpenPanel("long", "")
	tt = ui.NewTester(a.View, 1280, 640)
	tt.Frame()
	if r, ok := tt.Find("钉住的开始"); !ok || r.Y+r.H > 640 {
		t.Errorf("对话右侧面板：主按钮也要钉在底部：%v %v", ok, r)
	}
}

// askReg 是带开局插件问卡画法的注册表（页面弹框里画的就是对话里那张卡）。
func askReg() *plugin.Registry {
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "start-cards", Name: "开局卡", Cards: start.New().Cards})
	return reg
}

const askArgv = "run start hajime --idol i_card-skin-ttmr-3-0012 --difficulty pro"

func askPagesApp(t *testing.T) (*App, *SyncRunner, *fakeCall, *ui.Tester) {
	t.Helper()
	call := &fakeCall{resp: map[string]hiroapiResult{
		"run start hajime":                 askResult(),
		askArgv + " --support-upgrade yes": pendingResult("pu", "开局 初"),
		askArgv + " --support-upgrade no":  pendingResult("pn", "开局 初"),
	}}
	a, run := newPagesApp(call, askReg())
	tt := ui.NewTester(a.View, 1280, 800)
	a.RunArgs("开局", strings.Fields(askArgv))
	run.Drain()
	tt.Frame()
	return a, run, call, tt
}

// N278：页面上开局、CLI 问要不要升级支援卡：以弹框问（同确认框），不出提示条；点「升级」带 --support-upgrade yes 重新发起开局，
// 接着弹开局确认框。
func TestPageSupportUpgradeAskModal(t *testing.T) {
	a, run, call, tt := askPagesApp(t)
	for _, s := range []string{"发现了更好的支援卡，是否将支援卡升级？", "升级", "不升级", "取消"} {
		if !tt.HasText(s) {
			t.Errorf("弹框里没有 %q：%q", s, tt.Texts())
		}
	}
	if len(a.toasts) != 0 {
		t.Errorf("问卡不该出提示条：%+v", a.toasts)
	}
	if err := tt.Click("升级"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if !call.called(askArgv + " --support-upgrade yes") {
		t.Fatalf("点「升级」没带 yes 重发：%v", call.calls)
	}
	if _, c := a.pageAskWaiting(); c != nil {
		t.Errorf("点过还在问：%+v", c)
	}
	if !tt.HasText("确认开始") {
		t.Errorf("重发后没弹开局确认框：%q", tt.Texts())
	}
}

func TestPageSupportUpgradeAskNo(t *testing.T) {
	_, run, call, tt := askPagesApp(t)
	if err := tt.Click("不升级"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	if !call.called(askArgv+" --support-upgrade no") || call.called(askArgv+" --support-upgrade yes") {
		t.Fatalf("点「不升级」应带 no 重发：%v", call.calls)
	}
}

// Esc / 点外面 = 取消，不当成「不升级」：不重发，卡变成已取消。
func TestPageSupportUpgradeAskEscCancels(t *testing.T) {
	a, run, call, tt := askPagesApp(t)
	_, card := a.pageAskWaiting()
	if card == nil {
		t.Fatal("没在问")
	}
	tt.Key(0, ui.KeyEscape)
	run.Drain()
	tt.Frame()
	if len(call.calls) != 1 {
		t.Errorf("Esc 不该重发：%v", call.calls)
	}
	if card["status"] != "cancelled" {
		t.Errorf("Esc 后卡 %+v", card)
	}
	if tt.HasText("发现了更好的支援卡，是否将支援卡升级？") {
		t.Errorf("取消后弹框还在：%q", tt.Texts())
	}
}

// 页面上的「取消」按钮同样只关掉，不重发。
func TestPageSupportUpgradeAskCancelButton(t *testing.T) {
	a, run, call, tt := askPagesApp(t)
	_, card := a.pageAskWaiting()
	if err := tt.Click("取消"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if len(call.calls) != 1 || card["status"] != "cancelled" {
		t.Errorf("取消：calls=%v card=%+v", call.calls, card)
	}
}

// 连点两次开局出了两张问卡：只弹最新那张，旧的一并取消，不会一张张重新弹出来。
func TestPageSupportUpgradeAskOnlyLatest(t *testing.T) {
	a, run, _, tt := askPagesApp(t)
	_, old := a.pageAskWaiting()
	old["mark"] = "old"
	a.RunArgs("开局", strings.Fields(askArgv))
	run.Drain()
	tt.Frame()
	_, latest := a.pageAskWaiting()
	if latest == nil || latest["mark"] == "old" || old["status"] != "cancelled" {
		t.Errorf("旧问卡应取消：old=%+v latest=%+v", old, latest)
	}
}

// review #1：页面上开局问的卡，切到「AI 助手」后在那边弹出来、点了「升级」：重发的开局照样写进页面记录，
// 不写进对话（不然不走页面开局的预览确认、还把假的用户话塞进 AI 历史）。
func TestPageSupportUpgradeAskFromChatStaysInPages(t *testing.T) {
	a, run, call, tt := askPagesApp(t)
	before := len(a.pages.Messages)
	a.SetMode(ModeChat)
	tt.Frame()
	if !tt.HasText("发现了更好的支援卡，是否将支援卡升级？") {
		t.Fatalf("切到对话后问卡应照样弹出来：%q", tt.Texts())
	}
	if err := tt.Click("升级"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if !call.called(askArgv + " --support-upgrade yes") {
		t.Fatalf("点「升级」没带 yes 重发：%v", call.calls)
	}
	if got := len(a.pages.Messages); got != before+2 {
		t.Errorf("重发的开局应写进页面记录：%d → %d", before, got)
	}
	for _, th := range a.threads {
		for _, m := range th.Messages {
			if m.Text == "升级支援卡后开局" {
				t.Errorf("重发的开局写进了对话 %q", th.Title)
			}
		}
	}
}

// review #4：页面上有确认框在等时问卡先不弹（一次只弹一个）。
func TestPageSupportUpgradeAskWaitsForConfirm(t *testing.T) {
	a, run, _, tt := askPagesApp(t)
	a.addTo(a.pages, "agent", "", CardsFor(pendingResult("pw", "开局 初")))
	run.Drain()
	tt.Frame()
	if !tt.HasText("确认开始") {
		t.Fatalf("确认框应弹出来：%q", tt.Texts())
	}
	if tt.HasText("发现了更好的支援卡，是否将支援卡升级？") {
		t.Errorf("有确认框在等时问卡不该同时弹：%q", tt.Texts())
	}
}

// review #3：对话里点了问卡的「取消」要存盘，重开程序后不再是「待选择」。
func TestChatSupportUpgradeAskCancelSaved(t *testing.T) {
	ask, _ := AskCard(askResult().Error)
	call := &fakeCall{resp: map[string]hiroapiResult{}}
	store := newMem()
	a, run := newTestApp(store, call, func(context.Context, []Turn, string, string, func(string, string)) (Reply, error) {
		return Reply{Text: "好", Cards: []plugin.Card{ask}}, nil
	}, askReg())
	a.SetMode(ModeChat)
	tt := ui.NewTester(a.View, 1280, 800)
	a.Send("开局")
	run.Drain()
	tt.Frame()
	if err := tt.Click("取消"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	got := savedAsks(loadThreads(store))
	if len(got) != 1 || got[0]["status"] != "cancelled" {
		t.Errorf("取消没存盘：%+v", got)
	}
}

// review #3：上次运行留下、还在等的问卡（重发参数可能已经过时）重开程序后当作已取消，不能再点。
func TestLoadThreadsCancelsWaitingAsk(t *testing.T) {
	store := newMem(`{"ID":"t1","Title":"开局","Messages":[{"ID":"m1","Role":"agent","Cards":[` +
		`{"type":"support_upgrade","status":"waiting","args":["hajime"]},` +
		`{"type":"support_upgrade","status":"picked","picked":"yes","args":["hajime"]}]}]}`)
	got := savedAsks(loadThreads(store))
	if len(got) != 2 || got[0]["status"] != "cancelled" || got[1]["status"] != "picked" {
		t.Errorf("重开后的问卡：%+v", got)
	}
}

func savedAsks(ts []*Thread) []plugin.Card {
	var out []plugin.Card
	for _, th := range ts {
		for _, m := range th.Messages {
			for _, c := range m.Cards {
				if c["type"] == "support_upgrade" {
					out = append(out, c)
				}
			}
		}
	}
	return out
}
