package library

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func host() *plugintest.Host {
	return plugintest.New(map[string]string{
		"catalog lookup": `{"items":{}}`,
		"catalog sprite": `{"path":""}`,
		"info summary":   `{"account":{"plv":52,"ap":120,"ap_max":150},"kinds":{"supports":{"count":88,"scanned_at":"2026-11-20 21:10:00"},"memories":{"count":40,"scanned_at":"2026-11-18 20:00:00"},"idols":{"count":30,"scanned_at":null}}}`,
		"info supports":  `{"kind":"supports","scanned_at":"2026-11-20 21:10:00","items":[{"id":"s_card-2-0001","name":"一緒に行こう！","rarity":"SSR","attr":"Vo","level":50,"breaks":4}]}`,
	})
}

func cardView(t *testing.T, card plugin.Card) *ui.Tester {
	h, p := host(), New()
	v := p.Cards["info"]
	if v == nil {
		t.Fatal("资料库没认领 info 卡")
	}
	return ui.NewTester(func(c *ui.Context) { v(c, h, card) }, 760, 400)
}

func TestIdolInfoCardUsesIdolTemplate(t *testing.T) {
	tt := cardView(t, plugin.Card{"type": "info", "title": "偶像卡", "kind": "idols", "scannedAt": "2026-11-22 10:00:00",
		"items": []any{map[string]any{"id": "i_card-skin-ttmr-3-0012", "name": "【Luna say maybe】月村手毬", "title": "Luna say maybe", "idol": "月村手毬", "rarity": "SSR", "plan": "sense"}}})
	for _, s := range []string{"月村手毬", "Luna say maybe", "SSR", "偶像卡"} {
		if !tt.HasText(s) {
			t.Errorf("偶像卡没有 %q：%q", s, tt.Texts())
		}
	}
	for _, txt := range tt.Texts() {
		if strings.Contains(txt, "突破") || strings.Contains(txt, "Lv?") || txt == "?" {
			t.Errorf("偶像卡套了支援卡模板：%q", txt)
		}
	}
}

func TestSupportInfoCard(t *testing.T) {
	tt := cardView(t, plugin.Card{"type": "info", "kind": "supports", "items": []any{map[string]any{"id": "s_card-2-0001", "name": "一緒に行こう！", "rarity": "SSR", "attr": "Vo", "level": 50.0, "breaks": 4.0}}})
	if !tt.HasText("一緒に行こう！") || !tt.HasText("SSR Lv50 · 突破 4") {
		t.Errorf("支援卡：%q", tt.Texts())
	}
}

func TestContextHasAccountAndScanDates(t *testing.T) {
	h, p := host(), New()
	out := p.Context(context.Background(), h)
	for _, s := range []string{"PLv 52", "AP 120/150", "支援卡 88 张（11-20 扫过）", "回忆 40 张（11-18 扫过）", "偶像卡没扫描过"} {
		if !strings.Contains(out, s) {
			t.Errorf("上下文没有 %q：\n%s", s, out)
		}
	}
}

func TestScanPanelAsksForConfirm(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "scan") }), 520, 700)
	if err := plugintest.ClickButton(tt, "扫描支援卡"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != "run start scan-supports" {
		t.Errorf("扫描：%v", h.RunArgs_)
	}
}

func TestGreetingAndStarter(t *testing.T) {
	h, p := host(), New()
	p.Greeting(h)
	if g := p.Greeting(h); g != "PLv 52 · AP 120/150" {
		t.Errorf("问候小字 %q", g)
	}
	st := p.Starters(h)
	if len(st) != 1 || st[0].Say == "" {
		t.Errorf("资料库引导卡 %+v", st)
	}
}

func TestChoiceCardPicksIdol(t *testing.T) {
	h, p := host(), New()
	v := p.Cards["choice"]
	if v == nil {
		t.Fatal("资料库没认领 choice 卡")
	}
	card := plugin.Card{"type": "choice", "kind": "idols", "question": "要用哪张琴音？", "status": "waiting", "options": []any{
		map[string]any{"id": "i_card-a", "name": "【世界一可愛い私】藤田ことね", "idol": "藤田ことね", "title": "世界一可愛い私", "rarity": "SSR", "plan": "logic"},
		map[string]any{"id": "i_card-b", "name": "【Campus mode!!】藤田ことね", "idol": "藤田ことね", "title": "Campus mode!!", "rarity": "SSR", "plan": "logic"},
	}}
	tt := ui.NewTester(func(c *ui.Context) { v(c, h, card) }, 760, 400)
	tt.Frame()
	for _, s := range []string{"要用哪张琴音？", "世界一可愛い私", "Campus mode!!"} {
		if !tt.HasText(s) {
			t.Errorf("选择卡没有 %q：%q", s, tt.Texts())
		}
	}
	if err := tt.Click("选【Campus mode!!】藤田ことね"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if len(h.Asked) != 1 || !strings.Contains(h.Asked[0], "Campus mode!!") || strings.Contains(h.Asked[0], "i_card") || card["status"] != "picked" || card["picked"] != "i_card-b" {
		t.Fatalf("点选后 asked=%v card=%v", h.Asked, card)
	}
	_ = tt.Click("选【世界一可愛い私】藤田ことね")
	if len(h.Asked) != 1 {
		t.Errorf("选过了不该再发：%v", h.Asked)
	}
}

// CodeRabbit #79：助手还在回复时点选会被丢掉：这时不能选，也不锁卡
func TestChoiceCardWaitsWhileBusy(t *testing.T) {
	h, p := host(), New()
	h.Busy_ = true
	card := plugin.Card{"type": "choice", "kind": "idols", "status": "waiting", "options": []any{map[string]any{"id": "i_card-a", "name": "【A】藤田ことね", "idol": "藤田ことね", "title": "A"}}}
	tt := ui.NewTester(func(c *ui.Context) { p.Cards["choice"](c, h, card) }, 760, 400)
	tt.Frame()
	_ = tt.Click("选【A】藤田ことね")
	if len(h.Asked) != 0 || card["status"] != "waiting" {
		t.Errorf("忙的时候不该选：asked=%v card=%v", h.Asked, card)
	}
}

// CodeRabbit #79：卡名还没查到（只有编号）时不让选，不给玩家看编号
func TestChoiceCardWaitsForNames(t *testing.T) {
	h, p := host(), New()
	card := plugin.Card{"type": "choice", "kind": "idols", "status": "waiting", "options": []any{map[string]any{"id": "i_card-zzz"}}}
	tt := ui.NewTester(func(c *ui.Context) { p.Cards["choice"](c, h, card) }, 760, 400)
	tt.Frame()
	for _, s := range tt.Texts() {
		if strings.Contains(s, "i_card") {
			t.Errorf("露出了编号：%q", tt.Texts())
		}
	}
	for _, l := range []string{"选i_card-zzz", "选卡名还在查"} {
		_ = tt.Click(l)
	}
	if len(h.Asked) != 0 || card["status"] != "waiting" {
		t.Errorf("卡名没查到不该能选：asked=%v", h.Asked)
	}
}

func TestJobEndRefreshesListing(t *testing.T) {
	// 11-25 Windows：扫完要切走再切回来才看得到；任务结束后应重读
	h, p := host(), New()
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "supports") }, 400, 700)
	tt.Frame()
	h.Resp["info supports"] = hiroapi.Result{OK: true, Data: json.RawMessage(`{"kind":"supports","scanned_at":"2026-11-25 12:00:00","items":[{"id":"s_card-2-0002","name":"新しい支援","rarity":"SR","attr":"Da","level":40,"breaks":2}]}`)}
	tt.Frame()
	if tt.HasText("新しい支援") {
		t.Fatal("没结束就重读了（应该用缓存）")
	}
	p.OnJobEnd(h, "J1", &plugin.JobView{Job: &plugin.Job{ID: "J1", Kind: "scan-supports"}, State: "done"})
	tt.Frame()
	tt.Frame()
	if !tt.HasText("新しい支援") {
		t.Errorf("扫描结束后没重读：%q", tt.Texts())
	}
}

func TestFormationRowsReadable(t *testing.T) {
	tt := ui.NewTester(func(c *ui.Context) {
		formationRow(c, map[string]any{"kind": "memory", "set": 18.0, "filled": 0.0})
		formationRow(c, map[string]any{"kind": "support", "set": 3.0, "filled": 5.0})
	}, 400, 200)
	for _, s := range []string{"回忆 18 号", "空", "支援卡 3 号", "5 格"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q：%q", s, tt.Texts())
		}
	}
}

// 设计 5.7：扫描页顶部「一键全收集」发起 collect-all（同样走确认卡）
func TestScanPanelCollectAll(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "scan") }), 520, 700)
	if err := plugintest.ClickButton(tt, "一键全收集"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != "run start collect-all" {
		t.Errorf("一键全收集：%v", h.RunArgs_)
	}
}

// 设计 5.8：回忆信息卡带片覆盖（12 片里全读过几片、最旧哪天、有没有待补）
func TestMemoryInfoCardShowsSliceCoverage(t *testing.T) {
	tt := cardView(t, plugin.Card{"type": "info", "kind": "memories", "items": []any{map[string]any{"card": "魅惑の視線", "timing": "mid"}},
		"slices": map[string]any{"done": 3.0, "total": 12.0, "oldest": "2026-11-26 04:00:00", "pending": []any{"logic:hif"}}})
	if !tt.HasText("分组覆盖：已全扫 3/12 组 · 最旧 11-26 · 待补 1 组") {
		t.Errorf("回忆片覆盖：%q", tt.Texts())
	}
}

func TestScanPanelMemoryButtonIsIncremental(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "scan") }), 520, 800)
	if err := plugintest.ClickButton(tt, "扫描回忆"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != "run start scan-memories" {
		t.Errorf("补扫新回忆：%v", h.RunArgs_)
	}
}

// 设计 5.7 / D7：对话里「/全收集」发起一键全收集（同样走确认卡）
func TestCollectAllSlashCommand(t *testing.T) {
	h, p := host(), New()
	for _, cmd := range p.Commands {
		if cmd.Name == "全收集" && cmd.Run != nil {
			cmd.Run(h)
			if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != "run start collect-all" {
				t.Errorf("/全收集：%v", h.RunArgs_)
			}
			return
		}
	}
	t.Fatal("没有 /全收集 命令")
}

// 11-22：「资料库把资源站的信息用上：先加上中文信息，然后再加上图标、悬浮说明」
func TestLibraryRowsUseChineseNameIconAndTip(t *testing.T) {
	common.Shared.Reset() // 别的测试查过同一编号（当时资料库是空的）
	t.Cleanup(common.Shared.Reset)
	h := plugintest.New(map[string]string{
		"catalog lookup": `{"items":{"s_card-2-0001":{"kind":"supports","name":"一起走吧！","rarity":"SSR","text":"课程结束时 Vo 上升 +10"},` +
			`"p_card-01-act-2_001":{"kind":"memories","name":"成长痛","asset":"card-p_card-01-act-2_001","text":"好调 +2 回合"}}}`,
		"catalog sprite": `{"path":"/tmp/none.webp"}`,
	})
	v := New().Cards["info"]
	for _, tc := range []struct {
		card          plugin.Card
		name, tip, ja string
	}{
		{plugin.Card{"type": "info", "kind": "supports", "items": []any{map[string]any{"id": "s_card-2-0001", "name": "一緒に行こう！", "rarity": "SSR", "attr": "Vo", "level": 50.0, "breaks": 4.0}}}, "一起走吧！", "课程结束时 Vo 上升 +10", "一緒に行こう！"},
		{plugin.Card{"type": "info", "kind": "memories", "items": []any{map[string]any{"card_id": "p_card-01-act-2_001", "card": "成長痛", "timing": "mid", "stats": map[string]any{"Vo": 100.0, "Da": 200.0, "Vi": 300.0}}}}, "成长痛", "好调 +2 回合", "成長痛"},
	} {
		tt := ui.NewTester(func(c *ui.Context) { v(c, h, tc.card) }, 760, 400)
		tt.Frame()
		tt.Frame()
		r, ok := tt.Find(tc.name)
		if !ok {
			t.Errorf("%v 应显示中文名 %q：%q", tc.card["kind"], tc.name, tt.Texts())
			continue
		}
		tt.Move(r.X+r.W/2, r.Y+r.H/2)
		tt.Advance(2e9)
		tt.Frame()
		if !tt.HasText(tc.tip) {
			t.Errorf("%v 悬停应显示效果：%q", tc.card["kind"], tt.Texts())
		}
		// CodeRabbit #92：中文名后面跟日文原名（行里和悬停说明都有）
		if !tt.HasText(tc.ja) {
			t.Errorf("%v 应保留日文原名 %q：%q", tc.card["kind"], tc.ja, tt.Texts())
		}
	}
}

// D3：游戏设置有不对的开关时给「一键改好」，点了走确认（check-settings --fix）；都对（含要 OFF 的那项）时不给。
func TestGameSettingsFixButton(t *testing.T) {
	run := func(items string) (*plugintest.Host, *ui.Tester) {
		h := plugintest.New(map[string]string{
			"catalog lookup":     `{"items":{}}`,
			"info game-settings": `{"kind":"game_settings","scanned_at":"2026-11-26 05:00:00","items":` + items + `}`,
		})
		p := New()
		return h, ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "game_settings") }), 620, 600)
	}
	h, tt := run(`[{"item":"未読早送り","state":"ON","want":"ON"},{"item":"親愛度映像跳过","state":"OFF","want":"ON"}]`)
	tt.Frame()
	if err := plugintest.ClickButton(tt, "一键修正"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != "run start check-settings --fix" {
		t.Errorf("一键修正：%v", h.RunArgs_)
	}
	_, tt = run(`[{"item":"未読早送り","state":"OFF","want":"OFF"},{"item":"親愛度映像跳过","state":"ON","want":"ON"}]`)
	tt.Frame()
	if _, ok := tt.AccessByRole(ui.RoleButton, "一键修正"); ok {
		t.Error("都是要的状态，不该给「一键修正」")
	}
}
