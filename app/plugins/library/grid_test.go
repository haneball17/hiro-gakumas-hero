package library

import (
	"fmt"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// gridOn 把设置「卡片显示」换成网格（on）或列表，测试结束换回没接设置的样子。
func gridOn(t *testing.T, on bool) {
	t.Helper()
	old := common.GridView
	common.GridView = func() bool { return on }
	t.Cleanup(func() { common.GridView = old })
}

// 支援卡筛选：同一组里几项是「或」，组和组之间是「且」，一项都不选的组不限
func TestGridSupportFilter(t *testing.T) {
	card := map[string]any{"rarity": "SSR", "type": "SupportCardType_Dance"}
	meta := supportMeta{Plan: "PLAN2"}
	meta.Events = append(meta.Events, struct {
		Card string `json:"card"`
		Item string `json:"item"`
	}{Item: "pitem_00-3-010-0"})
	chosen := map[string]map[string]bool{
		"rarity": {"SSR": true, "SR": true},
		"attr":   {"da": true},
		"plan":   {"PLAN2": true},
		"reward": {"item": true},
	}
	if !supportMatches(chosen, card, meta) {
		t.Fatal("每组都对上了，应留下")
	}
	chosen["attr"] = map[string]bool{"assist": true}
	if supportMatches(chosen, card, meta) {
		t.Fatal("类型不对，应筛掉")
	}
	delete(chosen, "attr")
	chosen["reward"] = map[string]bool{"card": true}
	if supportMatches(chosen, card, meta) {
		t.Fatal("事件只给 P 道具，选技能卡时应筛掉")
	}
	chosen["reward"] = map[string]bool{}
	if !supportMatches(chosen, card, meta) {
		t.Fatal("一项都不选的组不限")
	}
	if supportAttr(map[string]any{"attr": "Vo"}, supportMeta{}) != "vo" || supportAttr(map[string]any{}, supportMeta{Type: "visual"}) != "vi" {
		t.Fatal("扫描的属性和资料库的类型都要认")
	}
}

// 搜索：几个词都要对上；编号、扫描读到的日文名、资料库的中文名都认，不分大小写
func TestGridSearch(t *testing.T) {
	g := gridState{supports: map[string]supportMeta{"s_card-1-0000": {Name: map[string]string{"zh": "认真拉伸运动", "ja": "念入りにストレッチ"}}}}
	idol := map[string]any{"id": "i_card-skin-shro-3-018", "idol": "篠澤広", "name": "【ガラクタロード】篠澤広"}
	e := &common.Entry{Name: "【荆棘之路】筱泽广"}
	for _, q := range []string{"荆棘 筱泽", "ガラクタロード", "SHRO-3-018", ""} {
		if !g.gridMatch("idols", idol, e, q) {
			t.Errorf("搜 %q 没对上", q)
		}
	}
	if g.gridMatch("idols", idol, e, "筱泽 美铃") {
		t.Error("不相干的词也对上了")
	}
	if !g.gridMatch("supports", map[string]any{"id": "s_card-1-0000"}, nil, "拉伸") {
		t.Error("支援卡应按资料库的中文名搜")
	}
	if !g.gridMatch("memories", map[string]any{"card_id": "p_card-01-act-2_001", "card": "成長痛"}, nil, "p_card-01") {
		t.Error("回忆应按回忆技能卡编号搜")
	}
}

// 页面里按设置画：列表一行一张、网格横着排；对话右侧的窄面板两种设置下都一行一张
func TestLibraryGridLayout(t *testing.T) {
	for _, grid := range []bool{false, true} {
		t.Run(fmt.Sprintf("grid=%t", grid), func(t *testing.T) {
			gridOn(t, grid)
			for kind, field := range map[string]string{"idols": "name", "supports": "name", "memories": "card"} {
				t.Run(kind, func(t *testing.T) {
					h := plugintest.New(map[string]string{"info " + kind: fmt.Sprintf(`{"items":[{%q:"甲卡片"},{%q:"乙卡片"}]}`, field, field)})
					p := New()
					check := func(tt *ui.Tester, wantGrid bool) {
						t.Helper()
						tt.Frame()
						a, aOK := tt.Find("甲卡片")
						b, bOK := tt.Find("乙卡片")
						if !aOK || !bOK || (wantGrid && b.X <= a.X+100) || (!wantGrid && (b.X != a.X || b.Y <= a.Y)) {
							t.Fatalf("wantGrid=%t：甲 %v (%t)，乙 %v (%t)", wantGrid, a, aOK, b, bOK)
						}
					}
					check(ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.SidePanel(c, h, kind) }), 340, 720), false)
					check(ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, kind) }), 900, 720), grid)
				})
			}
		})
	}
}

// 网格：支援卡按类型筛、偶像卡按角色头像筛，选中的条件留着；超过一页时翻页
func TestLibraryGridFilters(t *testing.T) {
	gridOn(t, true)
	h := plugintest.New(map[string]string{
		"info supports": `{"items":[{"id":"s_card-x-1","name":"声乐甲","attr":"Vo","rarity":"SSR"},{"id":"s_card-x-2","name":"舞蹈乙","attr":"Da","rarity":"SR"}]}`,
		"info idols": `{"items":[{"id":"i_card-shro-3-901","name":"【A】篠澤広","title":"A卡","idol":"篠澤広","rarity":"SSR"},` +
			`{"id":"i_card-hski-3-901","name":"【B】花海咲季","title":"B卡","idol":"花海咲季","rarity":"SSR"}]}`,
	})
	p := New()
	route := "supports"
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, route) }), 900, 900)
	tt.Frame()
	for _, label := range []string{"筛选", "舞蹈"} {
		if err := tt.Click(label); err != nil {
			t.Fatalf("%s：%v %q", label, err, tt.Texts())
		}
		tt.Frame()
	}
	if !tt.HasText("舞蹈乙") || tt.HasText("声乐甲") {
		t.Fatalf("按类型筛选不对：%q", tt.Texts())
	}

	route = "idols"
	tt.Frame()
	if err := tt.Click("按角色筛选"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "花海咲季"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if !tt.HasText("【B卡】") || tt.HasText("【A卡】") {
		t.Fatalf("按角色筛选不对：%q", tt.Texts())
	}
	if len(h.RunArgs_) != 0 {
		t.Fatal("筛选不应发起任务")
	}
}

func TestLibraryGridPages(t *testing.T) {
	gridOn(t, true)
	items := ""
	for i := range gridPageSize + 2 {
		if i > 0 {
			items += ","
		}
		items += fmt.Sprintf(`{"card":"回忆%02d"}`, i)
	}
	h := plugintest.New(map[string]string{"info memories": `{"items":[` + items + `]}`})
	p := New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "memories") }), 900, 1400)
	tt.Frame()
	if !tt.HasText("1 / 2 页") || !tt.HasText("回忆00") || tt.HasText(fmt.Sprintf("回忆%02d", gridPageSize)) {
		t.Fatalf("第 1 页：%q", tt.Texts())
	}
	if err := tt.Click("下一页"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("2 / 2 页") || tt.HasText("回忆00") || !tt.HasText(fmt.Sprintf("回忆%02d", gridPageSize+1)) {
		t.Fatalf("第 2 页：%q", tt.Texts())
	}
}
