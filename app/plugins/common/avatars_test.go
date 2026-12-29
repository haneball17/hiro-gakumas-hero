package common

import (
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func TestCharacterKey(t *testing.T) {
	for _, id := range []string{"i_card-shro-3-018", "i_card-skin-shro-3-007"} {
		if got := CharacterKey(id, "", nil); got != "shro" {
			t.Errorf("%s 归到了 %q", id, got)
		}
	}
	// 没有编号的卡按偶像名归组（名字里的空白不算）
	names := map[string]string{"篠澤広": "shro"}
	if got := CharacterKey("", "篠澤 広", names); got != "shro" {
		t.Errorf("按偶像名归到了 %q", got)
	}
	if got := CharacterKey("", "倉本千奈", names); got != "倉本千奈" {
		t.Errorf("对不上的偶像名应原样当角色：%q", got)
	}
}

// 设置成网格时，偶像卡选择器是角色头像筛选 + 卡面网格；文字搜索和角色筛选叠加；点卡面照样选中
func TestIdolPickerGrid(t *testing.T) {
	old := GridView
	GridView = func() bool { return true }
	t.Cleanup(func() { GridView = old })
	h := plugintest.New(map[string]string{"info idols": `{"items":[` +
		`{"id":"i_card-shro-3-902","name":"【测试冠军】篠澤広","idol":"篠澤広","rarity":"SSR"},` +
		`{"id":"i_card-hski-3-902","name":"【测试唱歌】花海咲季","idol":"花海咲季","rarity":"SSR"},` +
		`{"id":"i_card-hski-1-902","name":"【测试制服】花海咲季","idol":"花海咲季","rarity":"R"}]}`})
	var p IdolPicker
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Draw(c, h, "start") }), 900, 900)
	tt.Frame()
	if _, ok := tt.AccessByRole(ui.RoleButton, "【测试冠军】篠澤広"); !ok {
		t.Fatalf("网格里没有卡：%q", tt.Texts())
	}
	if err := tt.Click("按角色筛选"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "花海咲季"); err != nil {
		t.Fatalf("%v %q", err, tt.Texts())
	}
	tt.Frame()
	if _, ok := tt.AccessByRole(ui.RoleButton, "【测试冠军】篠澤広"); ok {
		t.Fatal("选了花海咲季，篠澤広的卡应筛掉")
	}
	if err := plugintest.ClickButton(tt, "【测试唱歌】花海咲季"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if p.Chosen.ID != "i_card-hski-3-902" || p.Chosen.Idol != "花海咲季" || !tt.HasText("已选：【测试唱歌】花海咲季") {
		t.Fatalf("没选中：%+v %q", p.Chosen, tt.Texts())
	}
	p.Query = "制服"
	tt.Frame()
	if _, ok := tt.AccessByRole(ui.RoleButton, "【测试唱歌】花海咲季"); ok {
		t.Fatal("文字搜索应和角色筛选叠加")
	}
	if _, ok := tt.AccessByRole(ui.RoleButton, "【测试制服】花海咲季"); !ok {
		t.Fatalf("搜「制服」应留下制服卡：%q", tt.Texts())
	}
}
