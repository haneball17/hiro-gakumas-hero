package shell

import (
	"context"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

func welcomeReg() *plugin.Registry {
	r := viewReg()
	r.Add(&plugin.Plugin{ID: "w", Name: "w",
		Starters: func(plugin.Host) []plugin.Starter {
			return []plugin.Starter{
				{Label: "用月村手毬再打一把初", Sub: "上次 11-23", Say: "帮我用月村手毬打一把初"},
				{Label: "领日常奖励", Sub: "活動費、礼物、任务", Say: "帮我领日常奖励"},
			}
		},
		Greeting: func(plugin.Host) string { return "PLv 52 · AP 120/150" },
	})
	return r
}

func TestWelcomeIsCenteredWithStarters(t *testing.T) {
	asked := ""
	ask := func(_ context.Context, _ []Turn, text, _ string, _ func(string, string)) (Reply, error) {
		asked = text
		return Reply{Text: "好"}, nil
	}
	a, run := newTestApp(newMem(), &fakeCall{}, ask, welcomeReg())
	a.NewThread()
	tt := ui.NewTester(a.View, 1280, 800)
	for _, s := range []string{"制作人，今天也来培育吧", "PLv 52 · AP 120/150", "用月村手毬再打一把初", "领日常奖励"} {
		if !tt.HasText(s) {
			t.Errorf("新对话页没有 %q：%q", s, tt.Texts())
		}
	}
	in, ok := tt.AccessByRole(ui.RoleTextField, "输入框")
	if !ok {
		in, ok = tt.Access("输入框")
	}
	if !ok || in.Bounds.Y < 200 || in.Bounds.Y > 560 {
		t.Errorf("新对话时输入框应在中间：%+v %v", in.Bounds, ok)
	}
	if err := tt.Click("用月村手毬再打一把初"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if asked != "帮我用月村手毬打一把初" {
		t.Errorf("点引导卡要把话发出去，问了 %q", asked)
	}
	in2, _ := tt.Access("输入框")
	if in2.Bounds.Y < 650 {
		t.Errorf("有消息后输入框回到底部：%+v", in2.Bounds)
	}
	snap(t, tt, "welcome-after")
}

func TestPreviewWelcome(t *testing.T) {
	a, _ := newTestApp(newMem(), &fakeCall{}, nil, welcomeReg())
	a.NewThread()
	tt := ui.NewTester(a.View, 1280, 800)
	snap(t, tt, "welcome")
}

// 侧栏和新对话页（没有偶像卡面时）都用应用标志，不再是写「初」字的渐变方块。
func TestLogoInSidebarAndWelcome(t *testing.T) {
	a, _ := newTestApp(newMem(), &fakeCall{}, nil, viewReg())
	a.NewThread()
	tt := ui.NewTester(a.View, 1280, 800)
	n := 0
	for _, x := range tt.AccessAll() {
		if x.Role == ui.RoleImage && x.Name == "初星助手" {
			n++
		}
	}
	if n != 2 {
		t.Errorf("标志图出现 %d 次，要 2 次（侧栏 + 新对话页）", n)
	}
	for _, x := range tt.Texts() {
		if x == "初" {
			t.Error("新对话页不该再有写「初」字的方块")
		}
	}
}

// N340：右边面板开着时点「新对话」，欢迎页的引导卡和输入框还按 680 宽居中，左右溢出被裁、输入框被面板挡住。
// 窄窗口开着面板时（对话栏只剩约 400 宽），欢迎页内容要缩进对话栏、留出两边的内边距。
// Find 给的是被裁过的框：溢出时框正好贴着对话栏两边，所以按内边距判。
func TestWelcomeFitsChatColumnWithPanelOpen(t *testing.T) {
	for _, w := range []int{960, 1280} {
		a, _ := newTestApp(newMem(), &fakeCall{}, nil, welcomeReg())
		a.NewThread()
		a.OpenPanel("start", "")
		tt := ui.NewTester(a.View, w, 800)
		main := float32(w) - SidebarWidth
		pad := a.chatPad()
		left, right := SidebarWidth+pad, SidebarWidth+main*a.ui.chatPct/100-pad
		for _, s := range []string{"用月村手毬再打一把初", "领日常奖励", "输入框"} {
			r, ok := tt.Find(s)
			if !ok {
				t.Fatalf("w=%d 新对话页没有 %q：%q", w, s, tt.Texts())
			}
			if r.X < left-1 || r.X+r.W > right+1 {
				t.Errorf("w=%d %q 超出对话栏内边距 [%.0f, %.0f]：%+v", w, s, left, right, r)
			}
		}
		if w == 960 {
			snap(t, tt, "welcome-panel-open")
		}
	}
}

// #600 审（CodeRabbit）：最后一行落单的引导卡要和成对的卡一样宽（只占半行）。
// 原来落单时补一个空 Box 平分，可卡片的基础宽度会先抬到内边距 + 边框，空 Box 没有，两边分不均，落单卡宽 12px 左右。
func TestWelcomeLoneStarterSameWidthAsPair(t *testing.T) {
	reg := func(n int) *plugin.Registry {
		r := viewReg()
		all := []plugin.Starter{{Label: "AAAA一", Say: "a"}, {Label: "BBBB二", Sub: "x", Say: "b"}, {Label: "CCCC三", Sub: "y", Say: "c"}, {Label: "DDDD四", Say: "d"}}
		r.Add(&plugin.Plugin{ID: "w", Name: "w", Starters: func(plugin.Host) []plugin.Starter { return all[:n] }})
		return r
	}
	for _, w := range []int{1280, 960} {
		a, _ := newTestApp(newMem(), &fakeCall{}, nil, reg(4)) // 第一张整行，剩下三张：一行两张 + 一张落单
		a.NewThread()
		if w == 960 {
			a.OpenPanel("start", "")
		}
		tt := ui.NewTester(a.View, w, 900)
		width := func(s string) float32 {
			r, ok := tt.Find(s)
			if !ok {
				t.Fatalf("w=%d 没有 %q：%q", w, s, tt.Texts())
			}
			return r.W
		}
		b, c, d := width("BBBB二"), width("CCCC三"), width("DDDD四")
		if diff := b - c; diff > 1 || diff < -1 {
			t.Errorf("w=%d 成对两张不一样宽：%.1f / %.1f", w, b, c)
		}
		if diff := d - b; diff > 1 || diff < -1 {
			t.Errorf("w=%d 落单卡 %.1f 和成对卡 %.1f 不一样宽", w, d, b)
		}
	}
}
