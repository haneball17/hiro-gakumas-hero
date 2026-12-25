package start

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// planSnap 是待确认里固定的那份编成方案摘要（CLI 出待确认时存的 plan 字段）
func planSnap(t *testing.T, raw string) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal([]byte(raw), &m); err != nil {
		t.Fatal(err)
	}
	return m
}

const planJSON = `{"idol":{"name":"月村手毬"},"support":{"set":2,"own":[{"id":"s_card-2-0001","name":"A","level":60},{"id":"s_card-3-0012","name":"B","level":55},{"id":"s_card-3-0013","name":"C","level":50},{"id":"s_card-3-0014","name":"D","level":50},{"id":"s_card-3-0015","name":"E","level":45}],"rental":{"id":"s_card-3-0000","name":"租来的","estimated":true}},"memory":{"set":1,"chosen":[{"card_id":"p_card-01-act-2_001","name":"成長痛","timing":"mid","upgrade":0},{"name":"仕切り直し","timing":"mid","upgrade":1},{"name":"輝くキミへ","timing":"mid","upgrade":1},{"name":"アイドル宣言","timing":"mid","upgrade":0}]},"notes":[]}`

func host() *plugintest.Host {
	return plugintest.New(map[string]string{
		"catalog lookup": `{"items":{"i_card-skin-ttmr-3-0012":{"kind":"idols","name":"【Luna say maybe】月村手毬","rarity":"SSR","asset":"idol-i_card-ttmr-3-0012","attr":"Vo"},` +
			`"s_card-2-0001":{"kind":"supports","name":"支援卡甲","rarity":"SR","text":"课程结束时 Vo 上升 +10"},` +
			`"s_card-3-0000":{"kind":"supports","name":"租借乙","rarity":"SSR","text":"体力回复 +5"},` +
			`"p_card-01-act-2_001":{"kind":"memories","name":"成长痛","rarity":"SR","asset":"card-p_card-01-act-2_001","text":"好调 +2 回合"}}}`,
		"catalog sprite": `{"path":"/tmp/none.webp"}`,
		"info idols":     `{"items":[{"id":"i_card-skin-ttmr-3-0012","name":"【Luna say maybe】月村手毬","rarity":"SSR"},{"id":"i_card-skin-hski-3-0001","name":"篠澤広","rarity":"SSR"}]}`,
		"run status": `{"current":null,"recent":[
			{"id":"j1","kind":"hajime","state":"done","summary":"初","started_at":1763900000,"params":{"idol":"i_card-skin-ttmr-3-0012"}},
			{"id":"j2","kind":"hajime","state":"done","summary":"初","started_at":1763910000,"params":{"idol":"i_card-skin-ttmr-3-0012"}},
			{"id":"j3","kind":"nia","state":"failed","summary":"N.I.A","started_at":1763920000,"params":{"idol":"i_card-skin-hski-3-0001"}}]}`,
	})
}

func TestExplainHajime(t *testing.T) {
	h := host()
	p := New()
	// 第一次问：资料库在后台查（假宿主同步完成），第二次就有名字
	pd := hiroapi.Pending{Command: "hiro run start hajime --idol i_card-skin-ttmr-3-0012", Summary: "初", Plan: planSnap(t, planJSON)}
	p.Explain(h, pd)
	e, ok := p.Explain(h, pd)
	if !ok {
		t.Fatal("认不出 run start")
	}
	if e.Title != "开局 · 初" || !strings.Contains(e.Subtitle, "月村手毬") || !strings.Contains(e.Subtitle, "REGULAR") || e.Attr != "Vo" {
		t.Errorf("解读 %+v", e)
	}
	if e.Art != "/tmp/none.webp" {
		t.Errorf("卡面 %q", e.Art)
	}
	if len(e.Rows) == 0 || !strings.Contains(e.Rows[0][1], "沿用编成方案") {
		t.Errorf("编成行 %+v", e.Rows)
	}
	// 11-25 review：编成要列全，支援卡 6 张（5 张自有 + 租借）、回忆 4 份
	if len(e.Groups) != 2 || e.Groups[0].Title != "支援卡" || len(e.Groups[0].Items) != 6 || e.Groups[1].Title != "回忆" || len(e.Groups[1].Items) != 4 {
		t.Fatalf("编成分组 %+v", e.Groups)
	}
	if it := e.Groups[0].Items[5]; !strings.Contains(it.Name, "租借乙") || it.Tag != "租借" {
		t.Errorf("租借格 %+v", it)
	}
	if it := e.Groups[1].Items[1]; it.Name != "仕切り直し+" || it.Tag != "中间" {
		t.Errorf("回忆 %+v", it)
	}
	if !strings.Contains(e.Cost, "将消耗 1 次培育") {
		t.Errorf("代价 %q", e.Cost)
	}
}

// 待确认里 command 只有「run start」（CLI 存的是命令名），种类和参数在 args 里（11-25 review：所有确认卡都退回兜底样式）
func TestExplainFromArgs(t *testing.T) {
	h, p := host(), New()
	pd := hiroapi.Pending{Command: "run start", Summary: "初", Args: map[string]any{
		"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012", "difficulty": "pro", "support_set": nil, "no_llm": false, "command": nil}}
	p.Explain(h, pd)
	e, ok := p.Explain(h, pd)
	if !ok || e.Title != "开局 · 初" || !strings.Contains(e.Subtitle, "月村手毬") || !strings.Contains(e.Subtitle, "PRO") {
		t.Fatalf("按 args 解读 %+v", e)
	}
	if _, ok := p.Explain(h, hiroapi.Pending{Command: "run start"}); ok {
		t.Error("没有 args 也没有种类，不该认")
	}
}

// CodeRabbit #198：刷回忆确认卡上的转写目标写卡名，不露编号；填的就是卡名的照原样。
func TestExplainFarmTargetShowsName(t *testing.T) {
	h, p := host(), New()
	pd := hiroapi.Pending{Command: "run start", Summary: "初", Args: map[string]any{
		"kind": "hajime", "command": "resume", "idol": "i_card-skin-ttmr-3-0012", "farm": "bad", "farm_target": "p_card-01-act-2_001,輝くキミへ"}}
	p.Explain(h, pd)
	e, ok := p.Explain(h, pd)
	if !ok {
		t.Fatal("没认出")
	}
	got := ""
	for _, r := range e.Rows {
		if r[0] == "转写目标" {
			got = r[1]
		}
	}
	if got != "成长痛、輝くキミへ" {
		t.Errorf("转写目标 %q（%+v）", got, e.Rows)
	}
}

// 不是培育的任务不能写「用掉 1 次培育」（11-25 review）
func TestExplainNonProduceKinds(t *testing.T) {
	h, p := host(), New()
	cases := []struct {
		args        map[string]any
		title, cost string
	}{
		{map[string]any{"kind": "write-formation", "dry_run": true}, "对比编成差异", "仅读取画面，不修改数据"},
		{map[string]any{"kind": "write-formation", "scenario": "hajime"}, "写入游戏编成", "将修改游戏内编成"},
		{map[string]any{"kind": "main-task"}, "执行初星课题", "将操作游戏"},
		{map[string]any{"kind": "check-settings", "fix": true}, "修正游戏设置", "仅调整快进与跳过演出等 5 项开关"},
		{map[string]any{"kind": "story", "chapter": 2}, "阅读初星剧情", "将操作游戏"},
		{map[string]any{"kind": "contest-unit", "dry_run": true}, "查看竞赛编队总合力", "仅读取画面，不修改数据"},
		{map[string]any{"kind": "contest-unit"}, "自动竞赛编队", "将重排竞赛编队"},
		{map[string]any{"kind": "scan-memories"}, "扫描回忆", "仅读取画面，不修改数据"},
		{map[string]any{"kind": "selftest", "seconds": 5}, "自检", "仅读取画面，不修改数据"},
	}
	for _, c := range cases {
		e, ok := p.Explain(h, hiroapi.Pending{Command: "run start", Args: c.args})
		if !ok || e.Title != c.title || !strings.Contains(e.Cost, c.cost) || strings.Contains(e.Cost, "培育") {
			t.Errorf("%v → %+v", c.args, e)
		}
	}
}

func TestExplainOtherKinds(t *testing.T) {
	h, p := host(), New()
	if e, ok := p.Explain(h, hiroapi.Pending{Command: "hiro run start hif --command resume"}); !ok || e.Title != "继续 H.I.F" {
		t.Errorf("续打 %+v", e)
	}
	if e, ok := p.Explain(h, hiroapi.Pending{Command: "hiro run start daily"}); !ok || e.Title != "领日常奖励" {
		t.Errorf("日常 %+v", e)
	}
	if _, ok := p.Explain(h, hiroapi.Pending{Command: "hiro write-formation --scenario x"}); ok {
		t.Error("不是 run start 不该认")
	}
}

func TestPanelStartsWithChosenIdol(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	if err := tt.Click("初"); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("篠澤広"); err != nil {
		t.Fatalf("偶像列表：%v %q", err, tt.Texts())
	}
	if err := tt.Click("PRO"); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 {
		t.Fatalf("没发起：%v", h.RunArgs_)
	}
	got := strings.Join(h.RunArgs_[0], " ")
	if !strings.Contains(got, "run start hajime --command new --exam-search mid1,final,lesson --idol i_card-skin-hski-3-0001 --boost off --event off --difficulty pro") {
		t.Errorf("参数 %q", got)
	}
}

func TestContextCountsRecentAndFrequent(t *testing.T) {
	h, p := host(), New()
	p.Context(context.Background(), h) // 让资料库名字进缓存
	out := p.Context(context.Background(), h)
	for _, s := range []string{"初", "完成", "月村手毬（2 局）", "N.I.A（1 局）"} {
		if !strings.Contains(out, s) {
			t.Errorf("上下文里没有 %q：\n%s", s, out)
		}
	}
}

// produceDialog 打开首页「开始培育」弹窗（11-30），返回画弹窗的测试器。
func produceDialog(t *testing.T, h *plugintest.Host, p *plugin.Plugin) *ui.Tester {
	t.Helper()
	p.Starters(h) // 第一次在后台读最近几局（假宿主同步）
	st := p.Starters(h)
	if len(st) != 2 || st[0].Label != "开始培育" || st[0].Run == nil {
		t.Fatalf("首页第一张卡要是「开始培育」：%+v", st)
	}
	st[0].Run(h)
	tt := ui.NewTester(func(c *ui.Context) { p.Overlay(c, h) }, 900, 900)
	tt.Frame()
	return tt
}

// pickAndStart 在弹窗里选一项、点主按钮。
func pickAndStart(t *testing.T, tt *ui.Tester, option, primary string) {
	t.Helper()
	if err := plugintest.ClickButton(tt, option); err != nil {
		t.Fatalf("%v：%q", err, tt.Texts())
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, primary); err != nil {
		t.Fatalf("%v：%q", err, tt.Texts())
	}
	tt.Frame()
}

// 11-30：首页只两张卡「开始培育」「领日常奖励」，都先弹窗；「再打一把」并进开始培育弹窗。
func TestStartersFromRecentRuns(t *testing.T) {
	h, p := host(), New()
	tt := produceDialog(t, h, p)
	st := p.Starters(h)
	if !strings.HasPrefix(st[0].Sub, "上次：初 · 月村手毬") || st[0].Art != "/tmp/none.webp" || st[0].Action != "选择并开始" {
		t.Errorf("开始培育卡：%+v", st[0])
	}
	if st[1].Label != "领日常奖励" || st[1].Run == nil || st[1].Action != "勾选并开始" {
		t.Errorf("领日常奖励卡：%+v", st[1])
	}
	for _, want := range []string{"再打一把 初 · 月村手毬", "接着游戏里正在进行的培育", "选别的偶像"} {
		if !tt.HasText(want) {
			t.Errorf("弹窗里没有 %q：%q", want, tt.Texts())
		}
	}
	if len(h.RunArgs_) != 0 {
		t.Fatalf("点首页卡不能直接开局：%v", h.RunArgs_)
	}
	pickAndStart(t, tt, "再打一把 初 · 月村手毬", "再打一把")
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "run start hajime --boost off --event off --idol i_card-skin-ttmr-3-0012") {
		t.Errorf("再打一把：%v", h.RunArgs_)
	}
}

// CodeRabbit #197：偶像之路的参数是偶像名，资料库按编号查不到，照样给「再打一把」。
func TestStartersTowerByName(t *testing.T) {
	h, p := host(), New()
	h.Resp["run status"] = okResult(`{"current":null,"recent":[{"id":"j1","kind":"tower","state":"done","started_at":1764000000,"params":{"idol":"篠澤広"}}]}`)
	tt := produceDialog(t, h, p)
	if !tt.HasText("再打一把 偶像之路 · 篠澤広") {
		t.Errorf("偶像之路的再打一把：%q", tt.Texts())
	}
}

// CodeRabbit #198：重放不了的记录（刷回忆的局）不占名额、不挡住同一偶像更早的普通局；全都重放不了时只剩接着打和选别的偶像。
func TestStartersSkipUnreplayable(t *testing.T) {
	h, p := host(), New()
	h.Resp["run status"] = okResult(`{"current":null,"recent":[
		{"id":"f1","kind":"hajime","state":"done","started_at":1764000000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"resume","farm":"bad","farm_target":"輝くキミへ"}},
		{"id":"f2","kind":"hajime","state":"done","started_at":1763990000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"resume","farm":"bad","farm_target":"輝くキミへ"}},
		{"id":"j1","kind":"hajime","state":"done","started_at":1763900000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"new"}}]}`)
	tt := produceDialog(t, h, p)
	if !tt.HasText("再打一把 初 · 月村手毬") {
		t.Fatalf("刷回忆的局不占名额，下面那局普通的照样出：%q", tt.Texts())
	}

	h, p = host(), New()
	h.Resp["run status"] = okResult(`{"current":null,"recent":[
		{"id":"f1","kind":"hajime","state":"done","started_at":1764000000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"resume","farm":"bad"}}]}`)
	tt = produceDialog(t, h, p)
	for _, s := range tt.Texts() {
		if strings.HasPrefix(s, "再打一把") {
			t.Errorf("全都重放不了时不出再打一把：%q", tt.Texts())
		}
	}
}

// CodeRabbit #198：续打的记录缺难度时，「再打一把」不改成 new 按缺省开 REGULAR：不出这一项，找更早的完整记录。
func TestReplayResumeWithoutDifficulty(t *testing.T) {
	j := plugin.Job{Kind: "hajime", Params: map[string]any{"command": "resume", "idol": "i_card-skin-ttmr-3-0012"}}
	if replay(j, "手毬", "初") != nil {
		t.Error("续打记录缺难度：不能按缺省难度新开")
	}
	j.Params["difficulty"] = "master"
	if replay(j, "手毬", "初") == nil {
		t.Error("续打记录带了难度：照常再打一把")
	}
	hif := plugin.Job{Kind: "hif", Params: map[string]any{"command": "resume", "idol": "i_card-skin-ttmr-3-0012", "mode": "qualify"}}
	if replay(hif, "手毬", "H.I.F") == nil {
		t.Error("H.I.F 没有难度：续打记录照常再打一把")
	}

	h, p := host(), New()
	h.Resp["run status"] = okResult(`{"current":null,"recent":[
		{"id":"r1","kind":"hajime","state":"done","started_at":1764000000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"resume"}},
		{"id":"j1","kind":"hajime","state":"done","started_at":1763900000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"new","difficulty":"pro"}}]}`)
	tt := produceDialog(t, h, p)
	pickAndStart(t, tt, "再打一把 初 · 月村手毬", "再打一把")
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "--difficulty pro") {
		t.Errorf("按那局的难度开：%q", h.RunArgs_)
	}
}

// 没有最近几局：卡上写能做什么；弹窗里「选别的偶像」去开局页。
func TestStartersWithoutHistoryOpenPanel(t *testing.T) {
	h, p := host(), New()
	h.Resp["run status"] = okResult(`{"current":null,"recent":[]}`)
	tt := produceDialog(t, h, p)
	if st := p.Starters(h); st[0].Art != "" || !strings.Contains(st[0].Sub, "选别的偶像") {
		t.Errorf("没有最近几局时的卡：%+v", st[0])
	}
	pickAndStart(t, tt, "选别的偶像", "去开局页")
	if h.Panel != [2]string{"start", ""} || len(h.RunArgs_) != 0 {
		t.Errorf("选别的偶像要去开局页、不发起：%v %v", h.Panel, h.RunArgs_)
	}
}

func okResult(s string) hiroapi.Result { return hiroapi.Result{OK: true, Data: []byte(s)} }

func TestIdolPickerShowsChineseName(t *testing.T) {
	// 11-25 Windows：整页中文，只有偶像列表是扫描读到的日文
	h, p := host(), New()
	h.Resp["catalog lookup"] = hiroapi.Result{OK: true, Data: []byte(`{"items":{"i_card-skin-kcna-3-0099":{"kind":"idols","name":"【荆棘之路】仓本千奈","rarity":"SSR","asset":"idol-i_card-kcna-3-0099"}}}`)}
	h.Resp["info idols"] = hiroapi.Result{OK: true, Data: []byte(`{"items":[{"id":"i_card-skin-kcna-3-0099","name":"【ガラクタロード】倉本千奈","rarity":"SSR"}]}`)}
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	if err := tt.Click("初"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("【荆棘之路】仓本千奈") || tt.HasText("【ガラクタロード】倉本千奈") {
		t.Fatalf("没换成中文名：%q", tt.Texts())
	}
	if err := tt.Click("【荆棘之路】仓本千奈"); err != nil {
		t.Fatal(err)
	}
	if !tt.HasText("已选：【荆棘之路】仓本千奈") {
		t.Errorf("已选不是中文名：%q", tt.Texts())
	}
}

// 扫完偶像卡、一键全收集（也扫偶像卡）结束：偶像列表都要重读（12-03 群友：全收集后开局页还是扫描前的空列表）
func TestIdolScanJobsEndReloadList(t *testing.T) {
	for _, kind := range []string{"scan-idols", "collect-all"} {
		t.Run(kind, func(t *testing.T) {
			h, p := host(), New()
			tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
			if err := tt.Click("初"); err != nil {
				t.Fatal(err)
			}
			count := func() int {
				n := 0
				for _, c := range h.Calls {
					if strings.Join(c, " ") == "info idols" {
						n++
					}
				}
				return n
			}
			n := count()
			p.OnJobEnd(h, "J1", &plugin.JobView{Job: &plugin.Job{ID: "J1", Kind: kind}, State: "done"})
			tt.Frame()
			if m := count(); m != n+1 {
				t.Errorf("%s 结束没重读偶像列表：%d → %d", kind, n, m)
			}
		})
	}
}

// 确认卡上的编成方案只看待确认里固定的那份，不再另外去读 plan show（PR #79 CodeRabbit：缓存 1 分钟，方案改了卡上还是旧的）
func TestExplainUsesPendingPlanSnapshot(t *testing.T) {
	h, p := host(), New()
	pd := hiroapi.Pending{Command: "run start", Plan: planSnap(t, planJSON),
		Args: map[string]any{"kind": "write-formation", "scenario": "hajime"}}
	e, ok := p.Explain(h, pd)
	if !ok || len(e.Groups) != 2 || len(e.Groups[0].Items) != 6 || e.Groups[1].Items[0].Name != "成长痛" {
		t.Fatalf("写编成卡的方案分组 %+v", e.Groups)
	}
	// 方案换了（待确认里是另一份）：卡跟着待确认走，同一个 Plugin 连问两次也不串
	other := planSnap(t, `{"idol":{"name":"月村手毬"},"support":{"set":9,"own":[],"rental":null},"memory":{"set":8,"chosen":[{"name":"新回忆","timing":"mid","upgrade":0}]}}`)
	pd2 := hiroapi.Pending{Command: "run start", Plan: other, Args: map[string]any{"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012"}}
	e2, _ := p.Explain(h, pd2)
	if len(e2.Groups) != 1 || e2.Groups[0].Items[0].Name != "新回忆" || !strings.Contains(e2.Rows[0][1], "支援卡 9 号、回忆 8 号") {
		t.Errorf("第二张卡 %+v %+v", e2.Rows, e2.Groups)
	}
	if h.Called("plan show") {
		t.Error("不该再调 plan show")
	}
	// 没有快照（旧 CLI 出的待确认）：不画方案，也不去读
	e3, _ := p.Explain(h, hiroapi.Pending{Command: "run start", Args: map[string]any{"kind": "write-formation"}})
	if len(e3.Groups) != 0 || h.Called("plan show") {
		t.Errorf("没快照 %+v", e3.Groups)
	}
}

// 11-25 review：「租借在卡的最后打一个 tag，前面还是要图标；回忆也要图标，hover 展示详细信息」
func TestExplainItemsHaveIconsAndTips(t *testing.T) {
	h := host()
	p := New()
	pend := hiroapi.Pending{Command: "hiro run start hajime --idol i_card-skin-ttmr-3-0012", Summary: "初", Plan: planSnap(t, planJSON)}
	p.Explain(h, pend)
	e, _ := p.Explain(h, pend)
	sup, mem := e.Groups[0].Items, e.Groups[1].Items
	if sup[0].Name != "支援卡甲" || !strings.Contains(sup[0].Tip, "课程结束时 Vo 上升 +10") || !strings.Contains(sup[0].Tip, "Lv60") {
		t.Errorf("支援卡要用中文名、悬停带效果和等级：%+v", sup[0])
	}
	if r := sup[5]; r.Thumb == "" || r.Tag != "租借" || !strings.Contains(r.Tip, "租借") {
		t.Errorf("租借格要有图标、tag 和说明：%+v", r)
	}
	if m := mem[0]; m.Thumb == "" || m.Name != "成长痛" || !strings.Contains(m.Tip, "好调 +2 回合") {
		t.Errorf("回忆要有图标、中文名和效果说明：%+v", m)
	}
}

// G1-F3（11-26 小白验收）：方案还没定编成号（开局前挑空白编成位）时，确认卡按方案画、写明开局前要做什么，
// 不能写成「沿用游戏里当前选中的编成」（和上面那句「把编成方案写进去」说反了）。
func TestExplainPlanWithoutSetWhenPreparing(t *testing.T) {
	h, p := host(), New()
	noSet := strings.Replace(strings.Replace(planJSON, `"set":2`, `"set":null`, 1), `"set":1`, `"set":null`, 1)
	pd := hiroapi.Pending{Command: "run start", Plan: planSnap(t, noSet), Args: map[string]any{
		"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012", "prepare": true,
		"prepare_note": "先读一遍「初」的编成位，挑空着的把编成方案写进去"}}
	p.Explain(h, pd)
	e, ok := p.Explain(h, pd)
	if !ok {
		t.Fatal("没认出")
	}
	rows := map[string]string{}
	for _, r := range e.Rows {
		rows[r[0]] = r[1]
	}
	if !strings.Contains(rows["编成"], "按编成方案") || strings.Contains(rows["编成"], "沿用游戏里") {
		t.Errorf("编成行 %q", rows["编成"])
	}
	if !strings.Contains(rows["开局前"], "挑空着的") {
		t.Errorf("开局前 %q", rows["开局前"])
	}
	if len(e.Groups) == 0 {
		t.Error("应画出方案里的卡")
	}
}

// N65（G1 第 5 轮 11-27）：玩家在对话里同意覆盖（--overwrite），开局确认卡写明会换掉第几号编成里原来的卡；没同意不出这一行。
func TestExplainOverwriteConsentRow(t *testing.T) {
	h, p := host(), New()
	rowsOf := func(args map[string]any) map[string]string {
		e, ok := p.Explain(h, hiroapi.Pending{Command: "run start", Plan: planSnap(t, planJSON), Args: args})
		if !ok {
			t.Fatal("没认出")
		}
		rows := map[string]string{}
		for _, r := range e.Rows {
			rows[r[0]] = r[1]
		}
		return rows
	}
	base := func() map[string]any {
		return map[string]any{"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012", "prepare": true,
			"prepare_note": "把编成方案写进回忆编成 13 号（你同意覆盖，原来的卡会被换掉）"}
	}
	with := base()
	with["overwrite"] = "memory=13"
	if got := rowsOf(with)["指定覆盖"]; !strings.Contains(got, "回忆编成 13 号") || !strings.Contains(got, "覆盖") || strings.Contains(got, "支援卡") {
		t.Errorf("指定覆盖 %q", got)
	}
	if got, ok := rowsOf(base())["指定覆盖"]; ok {
		t.Errorf("没点名也出了这一行：%q", got)
	}
}

// N35（G1 第 3 轮 11-26）：写编成卡要写明写进第几号、会不会换掉原来的卡。
func TestWriteFormationCardNamesSets(t *testing.T) {
	h, p := host(), New()
	pd := hiroapi.Pending{Command: "run start", Plan: planSnap(t, planJSON), Access: "overwrite",
		Args: map[string]any{"kind": "write-formation", "scenario": "hajime", "support_set": 18, "memory_set": 12}}
	e, _ := p.Explain(h, pd)
	if len(e.Rows) != 1 || e.Rows[0][0] != "目标编成位" || e.Rows[0][1] != "支援卡编成 18 号、回忆编成 12 号（将覆盖原有编成）" {
		t.Errorf("写编成卡的编成号行 %+v", e.Rows)
	}
	// 没给编成号：用方案里的；只写回忆
	pd2 := hiroapi.Pending{Command: "run start", Plan: planSnap(t, `{"idol":{"name":"x"},"support":{"set":9,"own":[],"rental":null},"memory":{"set":8,"chosen":[]}}`),
		Access: "blank", Args: map[string]any{"kind": "write-formation", "scenario": "hajime", "what": "memory"}}
	e2, _ := p.Explain(h, pd2)
	if len(e2.Rows) != 1 || e2.Rows[0][1] != "回忆编成 8 号（空位）" {
		t.Errorf("只写回忆 %+v", e2.Rows)
	}
	// 只看差异：不出这一行
	e3, _ := p.Explain(h, hiroapi.Pending{Command: "run start", Args: map[string]any{"kind": "write-formation", "dry_run": true, "support_set": 3}})
	if len(e3.Rows) != 0 {
		t.Errorf("dry-run 不该有写进行 %+v", e3.Rows)
	}
}

// #122 review：日常选项的零值是不买、不抽（老用户照常点日常不该第一次就花金币）；不买时不传「另外要买的」；扭蛋次数有上限。
func TestDailyArgsDefaultSpendNothing(t *testing.T) {
	s := &state{}
	got := strings.Join(s.dailyArgs(), " ")
	if got != "--shop off --coin-gacha off" {
		t.Fatalf("缺省 %q", got)
	}
	s.shopItems = "再挑战券"
	if strings.Contains(strings.Join(s.dailyArgs(), " "), "shop-items") {
		t.Error("不买时不该传另外要买的")
	}
	s.shopMode, s.gachaMode, s.gachaN[0] = 1, 2, "999"
	got = strings.Join(s.dailyArgs(), " ")
	if !strings.Contains(got, "--shop recommended --shop-items 再挑战券") || !strings.Contains(got, fmt.Sprintf("--coin-gacha friend:%d", MaxGacha)) {
		t.Errorf("选了以后 %q", got)
	}
}

// CodeRabbit #122：偶像之路传偶像名（列表页按名字找路线），不传卡编号。
func TestTowerPassesBareIdolName(t *testing.T) {
	s := &state{}
	for i, m := range modes {
		if m.id == "tower" {
			s.mode = i
		}
	}
	s.pick.Chosen = common.IdolItem{ID: "i_card-skin-hski-3-001", Name: "【光景】篠泽广", Idol: "篠澤広"}
	a, _ := s.args()
	if a[len(a)-1] != "篠澤広" {
		t.Errorf("偶像之路参数 %q", a)
	}
	s.pick.Chosen.Idol = ""
	if a, _ := s.args(); a[len(a)-1] != "篠泽广" {
		t.Errorf("没有扫描名时去掉称号：%q", a)
	}
}

// 刷回忆：只有「初」；接着打时也带偶像卡和 --farm bad。
func TestFarmArgs(t *testing.T) {
	s := &state{}
	for i, m := range modes {
		if m.id == "hajime" {
			s.mode = i
		}
	}
	s.resume, s.farm, s.farmTarget = true, true, "p_card-02-act-3_186"
	if a, _ := s.args(); a != nil {
		t.Errorf("没选偶像卡不能发起：%q", a)
	}
	s.pick.Chosen = common.IdolItem{ID: "i_card-skin-hski-3-001", Name: "篠泽广"}
	a, label := s.args()
	got := strings.Join(a, " ")
	if !strings.Contains(got, "--farm bad --farm-target p_card-02-act-3_186 --idol i_card-skin-hski-3-001") || !strings.Contains(label, "刷回忆") {
		t.Errorf("%q %q", got, label)
	}
	s.farmTarget = ""
	if a, _ := s.args(); a != nil {
		t.Errorf("转写目标必填：%q", a)
	}
	// 审查 #198 第 8 条：程序不选租借回忆，刷回忆不能新开一局（按钮灰掉，提示先在游戏里开局再接着打）
	s.farmTarget, s.resume = "p_card-02-act-3_186", false
	if a, label := s.args(); a != nil || !strings.Contains(label, "接着游戏里正在进行的培育") {
		t.Errorf("刷回忆新开一局不能发起：%q %q", a, label)
	}
	s.resume = true
	s.farm = false
	if a, _ := s.args(); strings.Contains(strings.Join(a, " "), "farm") {
		t.Errorf("不勾不传：%q", a)
	}
}

// 审查 #198 第 8 条：上次是刷回忆（接着打）的局，首页不出「再打一把」（会变成刷回忆新开一局）；普通局照常。
func TestReplaySkipsFarm(t *testing.T) {
	j := plugin.Job{Kind: "hajime", Params: map[string]any{"command": "resume", "idol": "i_card-skin-hski-3-001", "difficulty": "regular", "farm": "bad", "farm_target": "輝くキミへ"}}
	if replay(j, "广", "初") != nil {
		t.Error("刷回忆的局不能按上次参数新开")
	}
	delete(j.Params, "farm")
	if replay(j, "广", "初") == nil {
		t.Error("普通局照常再打一把")
	}
}

// 每日免费刷新：缺省不传；勾了、又在买东西时才传 on。
func TestDailyArgsShopRefresh(t *testing.T) {
	s := &state{shopRefresh: true}
	if strings.Contains(strings.Join(s.dailyArgs(), " "), "shop-refresh") {
		t.Error("不买时不传免费刷新")
	}
	s.shopMode = 1
	if !strings.Contains(strings.Join(s.dailyArgs(), " "), "--shop-refresh on") {
		t.Errorf("勾了 %q", s.dailyArgs())
	}
}

// CodeRabbit #138 / #197：续打过的局（params 里有 resume_chain 并进来的 trace）再打一把：开新局，不带 --trace（run start 没这个参数）。
func TestReplayDropsTrace(t *testing.T) {
	j := plugin.Job{ID: "j1", Kind: "hif", Params: map[string]any{"command": "resume", "trace": "x-r1"}}
	run := replay(j, "篠澤広", "H.I.F")
	if run == nil {
		t.Fatal("应该能再打一把")
	}
	h := host()
	run(h)
	got := strings.Join(h.RunArgs_[len(h.RunArgs_)-1], " ")
	if strings.Contains(got, "--trace") || !strings.Contains(got, "--command new") {
		t.Errorf("参数 %q", got)
	}
	if j.Params["trace"] != "x-r1" {
		t.Error("不该改掉原局的参数")
	}
}

// CodeRabbit #197：旧的偶像之路记录 idol 是偶像卡编号（列表页按偶像名找）：不给「再打一把」。
func TestReplaySkipsOldTowerCardID(t *testing.T) {
	if replay(plugin.Job{ID: "j1", Kind: "tower", Params: map[string]any{"idol": "i_card-skin-hski-3-0001"}}, "x", "偶像之路") != nil {
		t.Error("旧记录不该给再打一把")
	}
	if replay(plugin.Job{ID: "j2", Kind: "tower", Params: map[string]any{"idol": "篠澤広"}}, "篠澤広", "偶像之路") == nil {
		t.Error("按偶像名记的应能再打一把")
	}
}

// 初 LEGEND（11-28 群友：唯独初 LEGEND 打不了）：开局页第 4 档是 legend，参数照传；续打不带难度（由任务层接上一段）
func TestArgsHajimeLegend(t *testing.T) {
	s := &state{mode: 1, diff: 3}
	s.pick.Chosen = idol{ID: "i_card-skin-hski-3-0001", Name: "篠澤広"}
	a, say := s.args()
	if got := strings.Join(a, " "); got != "run start hajime --command new --exam-search mid1,final,lesson --idol i_card-skin-hski-3-0001 --boost off --event off --difficulty legend" {
		t.Errorf("参数 %q", got)
	}
	if say != "开局 · 初（篠澤広）" {
		t.Errorf("说明 %q", say)
	}
	s.resume = true
	a, _ = s.args()
	if strings.Contains(strings.Join(a, " "), "--difficulty") {
		t.Errorf("续打不该带难度：%q", a)
	}
}

func TestExplainHajimeLegend(t *testing.T) {
	h := host()
	p := New()
	pd := hiroapi.Pending{Command: "hiro run start hajime --idol i_card-skin-ttmr-3-0012 --difficulty legend", Summary: "初", Plan: planSnap(t, planJSON)}
	p.Explain(h, pd)
	e, ok := p.Explain(h, pd)
	if !ok || !strings.Contains(e.Subtitle, "LEGEND") {
		t.Errorf("解读 %+v", e)
	}
}

// 11-30 界面美化：开局页「考试出牌」「刷回忆」收进「更多设置」（收起时写摘要）；有任务在跑时「开始」灰掉、写原因。
func TestStartPagePolish(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 900, 1400)
	tt.Frame()
	if err := tt.Click("初"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("更多设置 · 考试出牌：") || tt.HasText("BAD 育成刷回忆（目标评价 B）") {
		t.Errorf("收起时写摘要、不摊开选项：%q", tt.Texts())
	}
	if !tt.HasText("先选一张偶像卡") && !tt.HasText("先选好上面的设置") {
		t.Errorf("没选偶像时写原因：%q", tt.Texts())
	}
	h.Live = "j9"
	tt.Frame()
	if !tt.HasText("有任务在跑，跑完再开始") {
		t.Errorf("有任务在跑：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "开始")
	if len(h.RunArgs_) != 0 {
		t.Errorf("有任务在跑不能开始：%v", h.RunArgs_)
	}
}

// 改后 critique P1：「开始」「开始日常」钉在页面底部，窗口再矮也不用滚到底；日常一项没勾时写原因、点不动。
func TestStartButtonsPinned(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 420)
	tt.Frame()
	if a, ok := tt.AccessByRole(ui.RoleButton, "开始"); !ok || a.Bounds.Y+a.Bounds.H > 420 {
		t.Errorf("开局页：「开始」要在窗口里：%v %v", ok, a.Bounds)
	}
	td := ui.NewTester(plugintest.PageView(p, h, "daily"), 560, 360)
	td.Frame()
	a, ok := td.AccessByRole(ui.RoleButton, "开始日常")
	if !ok || a.Bounds.Y+a.Bounds.H > 360 {
		t.Fatalf("日常页：「开始日常」要在窗口里：%v %v", ok, a.Bounds)
	}
	if err := td.Click("全不选"); err != nil {
		t.Fatal(err)
	}
	td.Frame()
	if a, _ := td.AccessByRole(ui.RoleButton, "开始日常"); !a.Disabled || !td.HasText("至少勾选一项") {
		t.Errorf("一项没勾：点不动、写原因：%v %q", a.Disabled, td.Texts())
	}
}

// #270 审查：「更多设置」收起时也按存着的考试出牌（start-prefs.json）发命令、写摘要（原来只在展开时才读）。
func TestStartUsesSavedExamSearchWhenCollapsed(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	prefs := `{"exam_search":{"hajime":{"mid1":false,"final":false,"lesson":false}}}`
	if err := os.WriteFile(filepath.Join(h.HomeDir, "start-prefs.json"), []byte(prefs), 0o644); err != nil {
		t.Fatal(err)
	}
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	for _, s := range []string{"初", "篠澤広", "PRO"} {
		if err := tt.Click(s); err != nil {
			t.Fatalf("%s：%v %q", s, err, tt.Texts())
		}
	}
	tt.Frame()
	if tt.HasText("搜索：") {
		t.Errorf("收起时摘要也要按存着的选择（三场都快速）：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "--exam-search none") {
		t.Errorf("要按存着的选择发 --exam-search none：%v", h.RunArgs_)
	}
}

// #270 审查（行为变化，PR 里写明）：有任务在跑时开局页「开始」点不动、写原因，和首页弹窗一致。
func TestStartDisabledWhileJobRuns(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	for _, s := range []string{"初", "篠澤広", "PRO"} {
		if err := tt.Click(s); err != nil {
			t.Fatal(err)
		}
	}
	tt.Frame()
	if a, _ := tt.AccessByRole(ui.RoleButton, "开始"); a.Disabled {
		t.Fatalf("选好了、空闲时要能点：%q", tt.Texts())
	}
	h.Live = "j1"
	tt.Frame()
	a, _ := tt.AccessByRole(ui.RoleButton, "开始")
	_ = plugintest.ClickButton(tt, "开始")
	if !a.Disabled || len(h.RunArgs_) != 0 || !tt.HasText("有任务在跑，跑完再开始") {
		t.Errorf("有任务在跑：点不动、写原因：%v %v %q", a.Disabled, h.RunArgs_, tt.Texts())
	}
}

// #270 审查：接着打 H.I.F 时，收起摘要把选拔、本战两组都算上。
func TestMoreSummaryResumeHIF(t *testing.T) {
	s := &state{}
	for i, m := range modes {
		if m.id == "hif" {
			s.mode = i
		}
	}
	s.search.loaded = true
	s.search.set("hif-q", examRounds["hif-q"][0].key, true)
	s.resume = true
	got := s.moreSummary("hif", examGroups("hif", 0, true))
	if !strings.Contains(got, examRounds["hif-q"][0].name) || !strings.Contains(got, examRounds["hif-m"][0].name) {
		t.Errorf("接着打要写两组：%q", got)
	}
}

// 只开 H.I.F 本战（12-03 群反馈）：本战不走编成、用选拔得到的回忆，确认卡不能写「沿用游戏当前编成」。
func TestExplainHifMainNoFormationRow(t *testing.T) {
	h := host()
	p := New()
	pd := hiroapi.Pending{Command: "hiro run start hif --command new --mode main --idol i_card-skin-ttmr-3-0012", Summary: "H.I.F 本战"}
	e, ok := p.Explain(h, pd)
	if !ok {
		t.Fatal("认不出 run start")
	}
	// #372 评审：本战不选偶像，确认卡要写明打的是游戏里那一局
	if len(e.Rows) == 0 || e.Rows[0][0] != "编成" || !strings.Contains(e.Rows[0][1], "选拔") ||
		!strings.Contains(e.Rows[0][1], "以游戏为准") || strings.Contains(e.Rows[0][1], "当前编成") {
		t.Errorf("本战的编成行 %+v", e.Rows)
	}
}

// N278：开局确认卡的支援卡格子只在这一局开局前真要升级时写「Lv1→60」（现在等级 → 升到的等级）；
// 开关关着（没问、不升级）、玩家选了不升级、写入游戏编成时都只写现在等级，不暗示会升（review #2）。
func TestExplainSupportLevelReach(t *testing.T) {
	h, p := host(), New()
	snap := `{"idol":{"name":"月村手毬"},"support":{"set":2,"levels":%q,"own":[` +
		`{"id":"s_card-2-0001","name":"A","level":1,"level_now":1,"level_reach":60},` +
		`{"id":"s_card-3-0012","name":"B","level":50,"level_now":50,"level_reach":50},` +
		`{"id":"s_card-3-0013","name":"C","level":20,"level_now":20,"level_reach":40}],"rental":null},"memory":{"set":1,"chosen":[]}}`
	notes := func(levels string, extra map[string]any) string {
		args := map[string]any{"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012"}
		for k, v := range extra {
			args[k] = v
		}
		pd := hiroapi.Pending{Command: "run start", Plan: planSnap(t, fmt.Sprintf(snap, levels)), Args: args}
		e, _ := p.Explain(h, pd)
		if len(e.Groups) == 0 {
			t.Fatalf("没有支援卡组：%+v", e)
		}
		var out []string
		for _, it := range e.Groups[0].Items {
			out = append(out, it.Note)
		}
		return strings.Join(out, ",")
	}
	if got := notes("reach", nil); got != "Lv1,Lv50,Lv20" {
		t.Errorf("开关关着、没选升级：不该写升到几级：%v", got)
	}
	if got := notes("now", map[string]any{"support_upgrade": "no"}); got != "Lv1,Lv50,Lv20" {
		t.Errorf("按现在等级排的方案（不升级）：%v", got)
	}
	up := map[string]any{"support_upgrade": "yes", "prepare": true, "prepare_upgrade": "s_card-2-0001:60,s_card-3-0013:40"}
	if got := notes("reach", up); got != "Lv1→60,Lv50,Lv20→40" {
		t.Errorf("选了升级：%v", got)
	}
	// 清单里只有一张：只给那张写箭头
	up["prepare_upgrade"] = "s_card-2-0001:60"
	if got := notes("reach", up); got != "Lv1→60,Lv50,Lv20" {
		t.Errorf("只升清单里的卡：%v", got)
	}
	// 写入游戏编成（check-settings 没有升级这一步）：只写现在等级
	pd := hiroapi.Pending{Command: "run write-formation", Plan: planSnap(t, fmt.Sprintf(snap, "reach")),
		Args: map[string]any{"kind": "write-formation", "scenario": "hajime"}}
	e, _ := p.Explain(h, pd)
	if len(e.Groups) == 0 {
		t.Fatalf("写入游戏编成没有支援卡组：%+v", e)
	}
	for _, it := range e.Groups[0].Items {
		if strings.Contains(it.Note, "→") {
			t.Errorf("写入游戏编成不该写升级：%+v", e.Groups[0].Items)
		}
	}
}

// N278：玩家在问卡上点了「不升级」，重新发起的开局确认卡写明这件事；CLI 已经写进「开局前」时不重复。
func TestExplainSupportUpgradeNoRow(t *testing.T) {
	h, p := host(), New()
	rows := func(args map[string]any) []string {
		e, _ := p.Explain(h, hiroapi.Pending{Command: "run start", Plan: planSnap(t, planJSON), Args: args})
		var out []string
		for _, r := range e.Rows {
			out = append(out, r[0]+"="+r[1])
		}
		return out
	}
	const no = "没有升级支援卡：按现在的等级重排了方案"
	args := map[string]any{"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012", "support_upgrade": "no"}
	if got := strings.Join(rows(args), "\n"); strings.Count(got, no) != 1 {
		t.Errorf("不升级没写明：%q", got)
	}
	args["prepare"], args["prepare_note"] = true, "把编成方案写进支援卡编成 18 号；"+no
	if got := strings.Join(rows(args), "\n"); strings.Count(got, no) != 1 {
		t.Errorf("CLI 已写进开局前时不该再写一遍：%q", got)
	}
	yes := map[string]any{"kind": "hajime", "idol": "i_card-skin-ttmr-3-0012", "support_upgrade": "yes", "prepare": true,
		"prepare_note": "开局前：把 A Lv1→60 升级（约 207,700 Pt）"}
	if got := strings.Join(rows(yes), "\n"); strings.Contains(got, no) || !strings.Contains(got, "开局前=开局前：把 A Lv1→60 升级（约 207,700 Pt）") {
		t.Errorf("升级：%q", got)
	}
}
