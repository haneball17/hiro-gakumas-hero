package library

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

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

// N344：一键全收集的回忆改成增量后，扫描页留一个手动「全读回忆」（12 组全部重读）
func TestScanPanelFullMemoryButton(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "scan") }), 520, 800)
	if err := plugintest.ClickButton(tt, "全读回忆"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != "run start scan-memories --full" {
		t.Errorf("全读回忆：%v", h.RunArgs_)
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

// 11-30 界面美化：概况是三行可点的库存（点进列表），没扫过的那行去扫描页；账号数值一行。
func TestOverviewRowsOpenLists(t *testing.T) {
	h, p := host(), New()
	h.At = time.Date(2026, 11, 28, 12, 0, 0, 0, time.Local)
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 640, 800)
	tt.Frame()
	tt.Frame()
	for _, s := range []string{"PLv 52 · AP 120/150", "88 张 · 11-20 扫过（8 天前，可以重扫了）", "40 张 · 11-18 扫过（10 天前，可以重扫了）", "没扫描过 · 去扫描"} {
		if !tt.HasText(s) {
			t.Errorf("概况没有 %q：%q", s, tt.Texts())
		}
	}
	if err := plugintest.ClickButton(tt, "支援卡：88 张 · 11-20 扫过（8 天前，可以重扫了）"); err != nil {
		t.Fatal(err)
	}
	if h.Panel != [2]string{"library", "supports"} {
		t.Errorf("点支援卡那行去支援卡列表：%v", h.Panel)
	}
	if err := plugintest.ClickButton(tt, "偶像卡：没扫描过 · 去扫描"); err != nil {
		t.Fatal(err)
	}
	if h.Panel != [2]string{"library", "scan"} {
		t.Errorf("没扫过的去扫描页：%v", h.Panel)
	}
}

// 库存全空：空状态说为什么，主按钮「一键全收集」（发起走确认），另一个去扫描页。
func TestOverviewEmptyOffersCollectAll(t *testing.T) {
	h, p := host(), New()
	h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"account":null,"kinds":{}}`)}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 640, 800)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("库存还是空的") || !tt.HasText("首页数值还没读过") {
		t.Fatalf("空状态：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "一键全收集"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || !strings.HasSuffix(strings.Join(h.RunArgs_[0], " "), "run start collect-all") {
		t.Errorf("一键全收集：%v", h.RunArgs_)
	}
}

// 概况读不到：写原因、给重试（原来整块空白）；重试成功后出库存。
func TestOverviewErrorRetries(t *testing.T) {
	h, p := host(), New()
	good := h.Resp["info summary"]
	h.Resp["info summary"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "db", Message: "信息库打不开"}}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 640, 800)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("读不到库存") || !tt.HasText("信息库打不开") {
		t.Fatalf("出错：%q", tt.Texts())
	}
	h.Resp["info summary"] = good
	if err := plugintest.ClickButton(tt, "重试"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if tt.HasText("读不到库存") || !tt.HasText("88 张 · 11-20 扫过") { // 后面跟着「（N 天前）」
		t.Errorf("重试后出库存：%q", tt.Texts())
	}
}

// 列表空：空状态 +「去扫描」；列表读不到：原因 + 重试。
func TestListEmptyAndError(t *testing.T) {
	h, p := host(), New()
	h.Resp["info idols"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[],"scanned_at":null}`)}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "idols") }), 640, 800)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("还没有偶像卡的记录") {
		t.Fatalf("空列表：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "去扫描"); err != nil {
		t.Fatal(err)
	}
	if h.Panel != [2]string{"library", "scan"} {
		t.Errorf("去扫描页：%v", h.Panel)
	}

	h2, p2 := host(), New()
	h2.Resp["info memories"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "db", Message: "信息库打不开"}}
	t2 := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p2.Panel(c, h2, "memories") }), 640, 800)
	t2.Frame()
	t2.Frame()
	if !t2.HasText("读不到回忆") || !t2.HasText("信息库打不开") {
		t.Fatalf("列表出错：%q", t2.Texts())
	}
	n := 0
	for _, c := range h2.Calls {
		if strings.Join(c, " ") == "info memories" {
			n++
		}
	}
	if err := plugintest.ClickButton(t2, "重试"); err != nil {
		t.Fatal(err)
	}
	t2.Frame()
	m := 0
	for _, c := range h2.Calls {
		if strings.Join(c, " ") == "info memories" {
			m++
		}
	}
	if m != n+1 {
		t.Errorf("重试要再读一次：%d → %d", n, m)
	}
}

// 搜索：按钮也能搜；出错写「搜索出错」和原因，不说成「没找到」。
func TestSearchErrorIsNotNotFound(t *testing.T) {
	h, p := host(), New()
	h.Resp["catalog search 好调 --lang zh"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "no_catalog", Message: "资料库还没同步"}}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "search") }), 640, 800)
	tt.Frame()
	if a, ok := tt.AccessByRole(ui.RoleButton, "开始搜索"); !ok || !a.Disabled {
		t.Errorf("没填词时「搜索」点不动")
	}
	f, ok := tt.AccessByRole(ui.RoleTextField, "")
	for _, x := range tt.AccessAll() {
		if x.Role == ui.RoleTextField {
			f, ok = x, true
		}
	}
	if !ok {
		t.Fatal("没有搜索框")
	}
	tt.ClickAt(f.Bounds.X+f.Bounds.W/2, f.Bounds.Y+f.Bounds.H/2)
	tt.Type("好调")
	tt.Frame()
	if err := plugintest.ClickButton(tt, "开始搜索"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if !tt.HasText("搜索出错") || !tt.HasText("资料库还没同步") || tt.HasText("没找到") {
		t.Errorf("出错要写原因：%q", tt.Texts())
	}
}

// 改后 critique P1：扫到哪天后面写「N 天前」，一周以上提示可以重扫。
func TestAgo(t *testing.T) {
	h := plugintest.New(nil)
	h.At = time.Date(2026, 11, 28, 9, 0, 0, 0, time.Local)
	for in, want := range map[string]string{
		"2026-11-28 01:00:00": "（今天）", "2026-11-27 23:00:00": "（昨天）", "2026-11-25 10:00:00": "（3 天前）",
		"2026-11-21 10:00:00": "（7 天前，可以重扫了）", "坏的": "",
	} {
		if got := ago(h, in); got != want {
			t.Errorf("%s：%q，要 %q", in, got, want)
		}
	}
}

// #274 审查：一键全收集结束后概况和各列表重读（原来 jobListings 没有 collect-all，空状态和橙色按钮还在）。
func TestCollectAllEndRefreshesOverview(t *testing.T) {
	h, p := host(), New()
	h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"account":null,"kinds":{}}`)}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 640, 800)
	tt.Frame()
	tt.Frame()
	if !tt.HasText("库存还是空的") {
		t.Fatalf("先是空的：%q", tt.Texts())
	}
	h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"account":null,"kinds":{"supports":{"count":88,"scanned_at":"2026-11-20 21:10:00"}}}`)}
	p.OnJobEnd(h, "j1", &plugin.JobView{Job: &plugin.Job{ID: "j1", Kind: "collect-all", State: "done"}})
	tt.Frame()
	tt.Frame()
	if tt.HasText("库存还是空的") || !tt.HasText("88 张") {
		t.Errorf("一键全收集后要重读概况：%q", tt.Texts())
	}
}

// #274 审查：读出错后同一页不每帧重读（只读一次）；换个标签再回来会重试一次。
func TestOverviewErrorReadsOnceAndRetriesOnRouteChange(t *testing.T) {
	h, p := host(), New()
	h.Resp["info summary"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "db", Message: "信息库打不开"}}
	route := ""
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, route) }), 640, 800)
	for i := 0; i < 4; i++ {
		tt.Frame()
	}
	n := func() int {
		k := 0
		for _, c := range h.Calls {
			if strings.Join(c, " ") == "info summary" {
				k++
			}
		}
		return k
	}
	if n() != 1 {
		t.Errorf("出错后不每帧重读：读了 %d 次", n())
	}
	route = "scan"
	tt.Frame()
	route = ""
	tt.Frame()
	tt.Frame()
	if n() != 2 {
		t.Errorf("换标签再回来要重试一次：读了 %d 次", n())
	}
}

// #274 审查：列表读不到时标题行不写「读取中…」。
func TestListErrorMetaNotLoading(t *testing.T) {
	h, p := host(), New()
	h.Resp["info memories"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "db", Message: "信息库打不开"}}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "memories") }), 640, 800)
	tt.Frame()
	tt.Frame()
	if tt.HasText("读取中…") || !tt.HasText("读取失败") {
		t.Errorf("出错时标题行：%q", tt.Texts())
	}
}

// #274 审查：编成位空列表的按钮去编成方案页。
func TestFormationsEmptyGoesToPlan(t *testing.T) {
	h, p := host(), New()
	h.Resp["info formations"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[]}`)}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "formations") }), 640, 800)
	tt.Frame()
	tt.Frame()
	if err := plugintest.ClickButton(tt, "去编成方案页读取"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	if h.Panel != [2]string{"plan", ""} {
		t.Errorf("去编成方案页：%v", h.Panel)
	}
}

// #274 审查：搜索中不画上一次的结果；搜索中又提交的词记下，这次搜完接着搜，不静默丢掉、不重复发。
func TestSearchWhileSearching(t *testing.T) {
	h, p := host(), New()
	h.Resp["catalog search 好调 --lang zh"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[{"name":"好调卡","kind":"supports"}]}`)}
	h.Resp["catalog search 集中 --lang zh"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[{"name":"集中卡","kind":"supports"}]}`)}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "search") }), 640, 800)
	tt.Frame()
	var field ui.AccessInfo
	for _, x := range tt.AccessAll() {
		if x.Role == ui.RoleTextField {
			field = x
		}
	}
	typeAndSearch := func(q string) {
		tt.ClickAt(field.Bounds.X+field.Bounds.W/2, field.Bounds.Y+field.Bounds.H/2)
		tt.Key(ui.Cmd, ui.KeyA)
		tt.Type(q)
		tt.Frame()
		tt.Key(0, ui.KeyEnter)
		tt.Frame()
	}
	typeAndSearch("好调")
	if !tt.HasText("好调卡") {
		t.Fatalf("先搜到好调：%q", tt.Texts())
	}
	h.Hold = true
	typeAndSearch("集中")
	if tt.HasText("好调卡") || !tt.HasText("正在搜「集中」") {
		t.Errorf("搜索中不画上一次的结果：%q", tt.Texts())
	}
	typeAndSearch("集中2")
	if !tt.HasText("搜完接着搜「集中2」") {
		t.Errorf("搜索中又提交要记下：%q", tt.Texts())
	}
	h.Hold = true // 第二个词也先挂着
	h.Release()
	tt.Frame()
	calls := 0
	for _, c := range h.Calls {
		if strings.HasPrefix(strings.Join(c, " "), "catalog search") {
			calls++
		}
	}
	if calls != 3 { // 好调、集中、集中2 各一次
		t.Errorf("搜了 %d 次", calls)
	}
}

// 改后 critique P1：扫描页按钮写做什么（不是五个「开始扫描」）、写上次哪天扫过；有任务在跑时都点不动并写原因。
func TestScanPanelVerbsLastScanAndLive(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "scan") }), 640, 1000)
	tt.Frame()
	tt.Frame()
	for _, s := range []string{"扫支援卡", "扫回忆", "扫偶像卡", "上次 11-20 扫过", "还没扫过", "开始前让游戏停在首页"} {
		if !tt.HasText(s) {
			t.Errorf("扫描页没有 %q：%q", s, tt.Texts())
		}
	}
	if tt.HasText("开始扫描") {
		t.Error("按钮不再都叫「开始扫描」")
	}
	h.Live = "j1"
	tt.Frame()
	if !tt.HasText("有任务在跑或在等你确认：先处理完（确认或取消），再扫描") {
		t.Errorf("在跑要写原因：%q", tt.Texts())
	}
	for _, name := range []string{"一键全收集", "扫描支援卡"} {
		if a, ok := tt.AccessByRole(ui.RoleButton, name); !ok || !a.Disabled {
			t.Errorf("在跑时 %s 要点不动", name)
		}
	}
}

// #274 复核：库存空、有任务在跑 / 在等确认时，概况不给「一键全收集」，写原因；扫描页在等确认时也点不动。
func TestOverviewEmptyNoCollectWhileBusy(t *testing.T) {
	for _, busy := range []func(h *plugintest.Host){func(h *plugintest.Host) { h.Live = "j1" }, func(h *plugintest.Host) { h.Pending_ = true }} {
		h, p := host(), New()
		h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"account":null,"kinds":{}}`)}
		busy(h)
		tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 640, 800)
		tt.Frame()
		tt.Frame()
		if _, ok := tt.AccessByRole(ui.RoleButton, "一键全收集"); ok || !tt.HasText("有任务在跑或在等你确认：先处理完（确认或取消），再全收集") {
			t.Errorf("在忙时不给一键全收集：%q", tt.Texts())
		}
	}
	h, p := host(), New()
	h.Pending_ = true
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "scan") }), 640, 1000)
	tt.Frame()
	if a, ok := tt.AccessByRole(ui.RoleButton, "扫描支援卡"); !ok || !a.Disabled || !tt.HasText("有任务在跑或在等你确认：先处理完（确认或取消），再扫描") {
		t.Errorf("在等确认时扫描点不动、写清楚先处理确认：%q", tt.Texts())
	}
}

// 终审（低等级账号 PR ①）：一键全收集读了所有已开放的模式，编成位每行要写是哪个模式，不然三份「支援卡 3 号」分不清
func TestFormationRowShowsMode(t *testing.T) {
	tt := ui.NewTester(func(c *ui.Context) {
		formationRow(c, map[string]any{"mode": "nia", "kind": "memory", "set": 2.0, "filled": 0.0})
		formationRow(c, map[string]any{"mode": "hif", "kind": "support", "set": 3.0, "filled": 5.0})
	}, 400, 200)
	for _, s := range []string{"N.I.A 回忆 2 号", "H.I.F 支援卡 3 号"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q：%q", s, tt.Texts())
		}
	}
}

// N345：一键全收集 1–17 号 7 天读一次，这次没刷新、沿用上次读数的行写上哪天读的
func TestFormationRowMarksCarriedReading(t *testing.T) {
	tt := ui.NewTester(func(c *ui.Context) {
		formationRow(c, map[string]any{"mode": "hajime", "kind": "memory", "set": 4.0, "filled": 0.0,
			"carried": true, "read_at": "2026-12-10 10:00:00"})
		formationRow(c, map[string]any{"mode": "hajime", "kind": "memory", "set": 18.0, "filled": 0.0,
			"read_at": "2026-12-15 10:00:00"})
	}, 400, 200)
	if !tt.HasText("空（12-10 读）") {
		t.Errorf("沿用的读数要写哪天读的：%q", tt.Texts())
	}
	if tt.HasText("空（12-15 读）") {
		t.Errorf("这次读到的不写日期：%q", tt.Texts())
	}
}

// N70（g1r7 23:40）：第一次扫描失败后，「再试一次」只在几秒的提示条上，首页没有「库存还没扫完 / 去扫描」。
// 资料库给首页报一项「库存」：有没扫过的就写哪几类、给「去扫描」（进扫描页），可以先跳过、排在最后；都扫过就不报。
func TestHomeCheckWhenInventoryMissing(t *testing.T) {
	h, p := host(), New() // host()：支援卡、回忆扫过，偶像卡没扫过
	if p.Checks == nil {
		t.Fatal("资料库没给首页报库存")
	}
	got := p.Checks(h)
	if len(got) != 1 {
		t.Fatalf("库存提示：%+v", got)
	}
	ch := got[0]
	if ch.Name != "库存" || ch.OK || !ch.Option || !ch.Last || ch.Fix != "去扫描" || ch.Value != "偶像卡还没扫过" {
		t.Errorf("库存提示：%+v", ch)
	}
	ch.Run(h)
	if h.Panel != [2]string{"library", "scan"} {
		t.Errorf("「去扫描」去扫描页：%v", h.Panel)
	}
}

func TestHomeCheckAllMissing(t *testing.T) {
	h, p := host(), New()
	h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"account":null,"kinds":{}}`)}
	got := p.Checks(h)
	if len(got) != 1 || got[0].Value != "还没扫过，助手还不知道你有哪些卡" {
		t.Errorf("库存全空：%+v", got)
	}
}

func TestHomeCheckSilentWhenScannedOrUnknown(t *testing.T) {
	h, p := host(), New()
	h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"kinds":{"supports":{"count":1,"scanned_at":"2026-11-20 21:10:00"},` +
		`"memories":{"count":1,"scanned_at":"2026-11-20 21:10:00"},"idols":{"count":1,"scanned_at":"2026-11-20 21:10:00"}}}`)}
	if got := p.Checks(h); len(got) != 0 {
		t.Errorf("三类都扫过不该提示：%+v", got)
	}
	h2, p2 := host(), New()
	h2.Hold = true // 概况还没读回来：不知道扫没扫，不提示
	if got := p2.Checks(h2); len(got) != 0 {
		t.Errorf("还没读到概况不该提示：%+v", got)
	}
	h3, p3 := host(), New()
	h3.Resp["info summary"] = hiroapi.Result{Error: &hiroapi.CliError{Code: "db", Message: "信息库打不开"}}
	if got := p3.Checks(h3); len(got) != 0 {
		t.Errorf("概况读不到不该提示：%+v", got)
	}
}

// 扫完（任务结束作废概况）后重读：偶像卡扫过了，提示就没了。
func TestHomeCheckClearsAfterScan(t *testing.T) {
	h, p := host(), New()
	if len(p.Checks(h)) != 1 {
		t.Fatal("扫之前要提示")
	}
	h.Resp["info summary"] = hiroapi.Result{OK: true, Data: []byte(`{"kinds":{"supports":{"count":1,"scanned_at":"2026-11-20 21:10:00"},` +
		`"memories":{"count":1,"scanned_at":"2026-11-20 21:10:00"},"idols":{"count":30,"scanned_at":"2026-11-28 10:00:00"}}}`)}
	p.OnJobEnd(h, "j1", &plugin.JobView{Job: &plugin.Job{ID: "j1", Kind: "scan-idols"}, State: "done"})
	if got := p.Checks(h); len(got) != 0 {
		t.Errorf("扫完偶像卡还在提示：%+v", got)
	}
}
