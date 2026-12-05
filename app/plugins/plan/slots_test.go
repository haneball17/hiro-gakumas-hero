package plan

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

const slotsJSON = `{"mode":"hajime","support":[
 {"set":18,"state":"program","name":"Hiro Hajime Da","game_name":"Hiro Hajime Da","idol_name":"【Campus mode!!】篠澤広","main_attr":"Da","filled":5,"written_at":"2026-11-28 14:02:33","seen_at":"2026-11-28 14:05:00"},
 {"set":20,"state":"renamed","name":"Hiro Hajime Vo","game_name":"Mine","written_at":"2026-11-20 10:00:00","seen_at":"2026-11-28 14:05:00"},
 {"set":3,"state":"user","game_name":"干劲 蓝黄 烟花","filled":5}],
 "memory":[{"set":9,"state":"empty","game_name":"メモリー編成 9","filled":0}]}`

// 用户 11-28：我的编成按号码列，名字、给谁、是不是程序写的。
func TestMySlotsListsRegistry(t *testing.T) {
	h := host()
	h.Resp["plan slots"] = plugintest.New(map[string]string{"x": slotsJSON}).Resp["x"]
	p := New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 620, 2600)
	tt.Frame()
	tt.Frame()
	if err := tt.Click("游戏里的编成位"); err != nil { // 编成位在自己的分页里（12-02 改版）
		t.Fatal(err)
	}
	tt.Frame()
	for _, s := range []string{"我的编成（初）", "18 号", "Hiro Hajime Da", "程序写的", "游戏里改过名", "你自己的", "干劲 蓝黄 烟花", "9 号", "空"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q", s)
		}
	}
	if !h.Called("plan slots --mode hajime") {
		t.Error("没按当前模式读登记")
	}
}

// 编成名：只收英文、数字、空格，≤14 字；填了就带 --name，中文时「写进游戏」点不了。
func TestWriteFormationPassesName(t *testing.T) {
	h, p := host(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 620, 2600)
	tt.Frame()
	in, ok := tt.AccessByRole(ui.RoleTextField, "编成名")
	if !ok {
		t.Fatal("没有编成名输入框")
	}
	tt.ClickAt(in.Bounds.X+in.Bounds.W/2, in.Bounds.Y+in.Bounds.H/2)
	tt.Type("Hiro Hajime Da")
	tt.Frame()
	if err := plugintest.ClickButton(tt, "写入游戏"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || !strings.HasSuffix(strings.Join(h.RunArgs_[0], " "), "--scenario hajime --name=Hiro Hajime Da") {
		t.Errorf("写编成：%v", h.RunArgs_)
	}
	for in, bad := range map[string]bool{"": false, "off": false, "広 HIF": true, "ABCDEFGHIJKLMNO": true, "Hiro_HIF-Da.1": false} {
		if (CheckName(in) != "") != bad {
			t.Errorf("CheckName(%q) = %q", in, CheckName(in))
		}
	}
}
