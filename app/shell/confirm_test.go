package shell

import (
	"context"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func confirmApp(t *testing.T, expires float64) (*App, *SyncRunner, *fakeCall, *ui.Tester) {
	t.Helper()
	call := &fakeCall{resp: map[string]hiroapi.Result{
		"confirm p1": ok(`{"job":{"id":"j7","kind":"hajime"}}`),
		"cancel p1":  ok(`{"cancelled":true}`),
	}}
	ask := func(context.Context, []Turn, string, string, func(string, string)) (Reply, error) {
		return Reply{Text: "要开这一局吗？", Cards: []plugin.Card{ConfirmCard(hiroapi.Pending{ID: "p1", Command: "hiro run start hajime --idol i_card-x", Summary: "初", ExpiresAt: expires})}}, nil
	}
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "explain", Explain: func(_ plugin.Host, p hiroapi.Pending) (plugin.Explained, bool) {
		return plugin.Explained{Title: "开一局 初", Subtitle: "月村手毬 · 普通", Rows: [][2]string{{"编成", "沿用编成方案"}}, Cost: "会操作游戏 · 用掉 1 次培育"}, true
	}})
	a, run := newTestApp(newMem(), call, ask, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	a.Send("帮我用月村手毬打一把初")
	run.Drain()
	tt.Frame()
	return a, run, call, tt
}

func lastCards(a *App) []plugin.Card {
	ms := a.Current().Messages
	return ms[len(ms)-1].Cards
}

func TestConfirmCardShowsExplanationAndStarts(t *testing.T) {
	a, run, call, tt := confirmApp(t, 4102444800)
	for _, s := range []string{"开一局 初", "月村手毬 · 普通", "沿用编成方案", "会操作游戏 · 用掉 1 次培育", "待确认", "取消"} {
		if !tt.HasText(s) {
			t.Errorf("确认卡没有 %q：%q", s, tt.Texts())
		}
	}
	snap(t, tt, "confirm-waiting")
	if err := tt.Click("确认开始"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if !call.called("confirm p1") {
		t.Fatal("没调 confirm")
	}
	card := a.Current().Messages[1].Cards[0]
	if card["status"] != "confirmed" {
		t.Errorf("卡状态 %v", card["status"])
	}
	cards := lastCards(a)
	if cards[len(cards)-1]["type"] != "run" || cards[len(cards)-1]["jobId"] != "j7" {
		t.Errorf("没加对局卡：%+v", cards)
	}
	if tt.HasText("取消") {
		t.Error("确认过的卡不该还有按钮")
	}
	// 再按 Enter 不会再确认一次
	n := len(call.calls)
	tt.Key(0, ui.KeyEnter)
	run.Drain()
	if len(call.calls) != n {
		t.Errorf("重复确认：%v", call.calls[n:])
	}
}

func TestEnterOnEmptyInputConfirmsLatest(t *testing.T) {
	a, run, call, tt := confirmApp(t, 4102444800)
	a.d.Now = func() time.Time { return fixedNow.Add(2 * time.Second) } // 卡出现 1 秒以后
	tt.Key(0, ui.KeyEnter)
	run.Drain()
	if !call.called("confirm p1") {
		t.Error("输入框空时 Enter 应确认最新那张")
	}
}

func TestEscCancels(t *testing.T) {
	a, run, call, tt := confirmApp(t, 4102444800)
	a.d.Now = func() time.Time { return fixedNow.Add(2 * time.Second) }
	tt.Key(0, ui.KeyEscape)
	run.Drain()
	tt.Frame()
	if !call.called("cancel p1") || a.Current().Messages[1].Cards[0]["status"] != "cancelled" {
		t.Errorf("Esc 没取消：%v", call.calls)
	}
}

func TestEnterWithTextSendsInsteadOfConfirming(t *testing.T) {
	_, run, call, tt := confirmApp(t, 4102444800)
	tt.Type("等一下")
	tt.Key(0, ui.KeyEnter)
	run.Drain()
	if call.called("confirm") {
		t.Error("输入框有字时 Enter 不该确认")
	}
}

func TestExpiredConfirmShowsExpired(t *testing.T) {
	_, run, call, tt := confirmApp(t, float64(fixedNow.Unix()-10))
	if !tt.HasText("确认已过期：初") || tt.HasText("取消") {
		t.Errorf("过期显示：%q", tt.Texts())
	}
	tt.Key(0, ui.KeyEnter)
	run.Drain()
	if call.called("confirm") {
		t.Error("过期的不该确认")
	}
}

func TestConfirmCardSaysWhichPlugin(t *testing.T) {
	call := &fakeCall{}
	a, run := newTestApp(newMem(), call, nil, viewReg())
	card := ConfirmCard(hiroapi.Pending{ID: "p5", Command: "hiro run start daily", Summary: "领日常", ExpiresAt: 4102444800})
	card["from"] = "示例插件"
	a.Post("插件「示例插件」想要：领日常", card)
	run.Drain()
	tt := ui.NewTester(a.View, 1280, 800)
	if !tt.HasText("来自插件「示例插件」") {
		t.Errorf("确认卡没写来源：%q", tt.Texts())
	}
}

// I3：按键只认初星助手自己回的、出现超过 1 秒的那张；插件塞进来的卡只能点按钮。
func TestKeysIgnorePluginCardsAndFreshCards(t *testing.T) {
	call := &fakeCall{}
	a, run := newTestApp(newMem(), call, nil, viewReg())
	card := ConfirmCard(hiroapi.Pending{ID: "p5", Command: "hiro run start daily", Summary: "领日常", ExpiresAt: 4102444800})
	card["from"] = "示例插件"
	a.Post("", card)
	run.Drain()
	if a.keyOnEmptyInput(ui.KeyEnter) {
		t.Error("插件的卡不该被 Enter 确认")
	}
	own := ConfirmCard(hiroapi.Pending{ID: "p6", Command: "hiro run start daily", Summary: "领日常", ExpiresAt: 4102444800})
	a.Post("", own)
	if a.keyOnEmptyInput(ui.KeyEnter) {
		t.Error("刚出现的卡不该被 Enter 确认")
	}
	a.d.Now = func() time.Time { return fixedNow.Add(2 * time.Second) }
	if !a.keyOnEmptyInput(ui.KeyEnter) {
		t.Error("出现超过 1 秒的自家卡可以 Enter")
	}
	run.Drain()
	if !call.called("confirm p6") || call.called("confirm p5") {
		t.Errorf("确认了 %v", call.calls)
	}
}

// 解读不了的待确认：兜底样式也不显示命令名（11-25 review：「不要只展示 command run start，甚至指令名都不要显示」）
func TestConfirmFallbackHidesCommand(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{}}
	ask := func(context.Context, []Turn, string, string, func(string, string)) (Reply, error) {
		return Reply{Text: "好", Cards: []plugin.Card{ConfirmCard(hiroapi.Pending{ID: "p2", Command: "run start", Summary: "做点什么", ExpiresAt: 4102444800})}}, nil
	}
	a, run := newTestApp(newMem(), call, ask, viewReg())
	tt := ui.NewTester(a.View, 1280, 800)
	a.Send("随便")
	run.Drain()
	tt.Frame()
	if !tt.HasText("做点什么") {
		t.Fatalf("兜底标题：%q", tt.Texts())
	}
	for _, s := range tt.Texts() {
		if s == "命令" || s == "run start" {
			t.Errorf("兜底样式不该出现命令：%q", tt.Texts())
		}
	}
}

func TestPendingArgsSurviveCard(t *testing.T) {
	card := ConfirmCard(hiroapi.Pending{ID: "p3", Command: "run start", Args: map[string]any{"kind": "daily"}})
	p, ok := pendingOf(card)
	if !ok || p.Args["kind"] != "daily" {
		t.Errorf("卡里读回的待确认 %+v", p)
	}
}

// 11-30 critique P1-3 / P1-4：卡头写还剩多久过期（最后一分钟写「不到 1 分钟」）；键位是按键样式、紧贴按钮；代价行在；点了以后写「正在开始…」。
func TestConfirmCardPolish(t *testing.T) {
	a, run, _, tt := confirmApp(t, float64(fixedNow.Add(8*time.Minute+30*time.Second).Unix()))
	for _, s := range []string{"还剩 8 分钟", "Esc", "↵", "会操作游戏 · 用掉 1 次培育"} {
		if !tt.HasText(s) {
			t.Errorf("确认卡没有 %q：%q", s, tt.Texts())
		}
	}
	esc, _ := tt.Find("Esc")
	cancel, _ := tt.AccessByRole(ui.RoleButton, "取消")
	if esc.X-(cancel.Bounds.X+cancel.Bounds.W) > 8 {
		t.Errorf("Esc 要紧贴「取消」：%v %v", esc, cancel.Bounds)
	}
	_ = run
	a.ui.resolving = map[string]bool{"p1": true} // 点了确认、在等服务回话
	a.ui.resolvingAct = map[string]string{"p1": "confirm"}
	tt.Frame()
	if !tt.HasText("正在开始…") {
		t.Errorf("处理中要写在干什么：%q", tt.Texts())
	}
	if b, ok := tt.AccessByRole(ui.RoleButton, "确认开始"); !ok || !b.Disabled {
		t.Error("处理中按钮点不动（读屏名不变）")
	}

	_, _, _, t2 := confirmApp(t, float64(fixedNow.Add(40*time.Second).Unix()))
	if !t2.HasText("不到 1 分钟后过期") {
		t.Errorf("最后一分钟：%q", t2.Texts())
	}
}

func TestExpiresIn(t *testing.T) {
	now := fixedNow
	for _, c := range []struct {
		at   float64
		want string
	}{
		{0, ""}, {float64(now.Add(-time.Minute).Unix()), ""}, {float64(now.Add(30 * time.Second).Unix()), "不到 1 分钟后过期"},
		{float64(now.Add(10 * time.Minute).Unix()), "还剩 10 分钟"}, {float64(now.Add(2 * time.Hour).Unix()), ""},
	} {
		if got := expiresIn(now, c.at); got != c.want {
			t.Errorf("%v：%q，要 %q", c.at, got, c.want)
		}
	}
}

// 游戏没连上时确认卡上提醒一句（不挡，按钮照样能点：确认流程不变）。
func TestConfirmCardWarnsGameOff(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{"confirm p1": ok(`{"job":{"id":"j7","kind":"hajime"}}`)}}
	ask := func(context.Context, []Turn, string, string, func(string, string)) (Reply, error) {
		return Reply{Text: "要开这一局吗？", Cards: []plugin.Card{ConfirmCard(hiroapi.Pending{ID: "p1", Command: "hiro run start hajime", Summary: "初", ExpiresAt: 4102444800})}}, nil
	}
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "game", Checks: func(plugin.Host) []plugin.Check {
		return []plugin.Check{{Name: "游戏", Value: "没连上游戏", Fix: "检测连接"}}
	}})
	a, run := newTestApp(newMem(), call, ask, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	a.Send("开一局")
	run.Drain()
	tt.Frame()
	if !tt.HasText("游戏还没连上。先在左下角检测连接") {
		t.Fatalf("要提醒游戏没连上：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "确认开始"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	if !call.called("confirm p1") {
		t.Error("提醒不挡：照样能确认")
	}
}

// N259：游戏连上了、差权限（修复动作不是「检测连接」）时，确认卡照写原因，不叫人去检测连接。
func TestConfirmCardWarnsGamePermission(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{}}
	ask := func(context.Context, []Turn, string, string, func(string, string)) (Reply, error) {
		return Reply{Text: "要开这一局吗？", Cards: []plugin.Card{ConfirmCard(hiroapi.Pending{ID: "p1", Command: "hiro run start hajime", Summary: "初", ExpiresAt: 4102444800})}}, nil
	}
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "game", Checks: func(plugin.Host) []plugin.Check {
		return []plugin.Check{{Name: "游戏", Value: "Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限", Fix: "去设置"}}
	}})
	a, run := newTestApp(newMem(), call, ask, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	a.Send("开一局")
	run.Drain()
	tt.Frame()
	if !tt.HasText("游戏连接还差一步：Mac · PlayCover：已连接，但初星助手还没有「辅助功能」权限。") || tt.HasText("先在左下角检测连接") {
		t.Fatalf("要照写权限原因：%q", tt.Texts())
	}
}

// #277 审查：点的是「取消」时，在等回话期间取消键写「正在取消…」，主按钮不写「正在开始…」（不让人以为要开局了）。
func TestConfirmCardCancelingLabel(t *testing.T) {
	a, _, _, tt := confirmApp(t, 4102444800)
	a.ui.resolving = map[string]bool{"p1": true}
	a.ui.resolvingAct = map[string]string{"p1": "cancel"}
	tt.Frame()
	if !tt.HasText("正在取消…") || tt.HasText("正在开始…") {
		t.Errorf("取消中：%q", tt.Texts())
	}
}

// #277 审查：游戏连接检测中 / 还不知道时，确认卡不提醒「没连上」。
func TestConfirmCardNoWarnWhileProbing(t *testing.T) {
	for _, ch := range []plugin.Check{
		{Name: "游戏", Value: "正在检测游戏连接…", Busy: true, Fix: "检测连接"},
		{Name: "游戏", Value: "还没检测"},
	} {
		ch := ch
		call := &fakeCall{resp: map[string]hiroapi.Result{}}
		ask := func(context.Context, []Turn, string, string, func(string, string)) (Reply, error) {
			return Reply{Text: "要开这一局吗？", Cards: []plugin.Card{ConfirmCard(hiroapi.Pending{ID: "p1", Command: "hiro run start hajime", Summary: "初", ExpiresAt: 4102444800})}}, nil
		}
		reg := viewReg()
		reg.Add(&plugin.Plugin{ID: "game", Checks: func(plugin.Host) []plugin.Check { return []plugin.Check{ch} }})
		a, run := newTestApp(newMem(), call, ask, reg)
		tt := ui.NewTester(a.View, 1280, 800)
		a.Send("开一局")
		run.Drain()
		tt.Frame()
		if tt.HasText("游戏还没连上") {
			t.Errorf("%q：检测中 / 不知道时不提醒", ch.Value)
		}
	}
}
