package start

import (
	"path/filepath"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 开局页「使用双倍券」（12-04，12-06 用户改缺省）：缺省不勾（不消耗券）；勾上后发 --boost on，并且下次打开照旧；接着打不出这一项。
func TestBoostCheckboxDefaultsOffAndPersists(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	if err := tt.Click("初"); err != nil {
		t.Fatal(err)
	}
	if !tt.HasText("使用双倍券") {
		t.Fatalf("新开一局要有「使用双倍券」：%q", tt.Texts())
	}
	if err := tt.Click("篠澤広"); err != nil {
		t.Fatalf("偶像列表：%v %q", err, tt.Texts())
	}
	if err := tt.Click("使用双倍券"); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "--boost on") {
		t.Fatalf("勾选后要发 --boost on：%v", h.RunArgs_)
	}
	ss := searchState{}
	ss.load(h)
	if !ss.useBoost() || filepath.Base(ss.path) != "start-prefs.json" {
		t.Errorf("「用」要存下来：%+v", ss)
	}
	if err := tt.Click("接着游戏里正在进行的培育"); err != nil {
		t.Fatal(err)
	}
	if tt.HasText("使用双倍券") {
		t.Error("接着打不选双倍券")
	}
}

// 12-06 用户：没记过选择时不用券（开局参数是 --boost off，不是不带）。
func TestBoostNeverChosenStartsWithBoostOff(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	if err := tt.Click("初"); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("篠澤広"); err != nil {
		t.Fatalf("偶像列表：%v %q", err, tt.Texts())
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 {
		t.Fatalf("没发起：%v", h.RunArgs_)
	}
	got := strings.Join(h.RunArgs_[0], " ")
	if !strings.Contains(got, "--boost off") || strings.Contains(got, "--boost on") {
		t.Errorf("没选过要发 --boost off：%q", got)
	}
}

func TestBoostDefaultArgsAndRow(t *testing.T) {
	var ss searchState
	if got := strings.Join(ss.boostArgs(), " "); got != "--boost off" {
		t.Errorf("缺省 %q", got)
	}
	if row, ok := boostRow(map[string]string{"boost": "off"}); !ok || row != [2]string{"双倍券", "不用"} {
		t.Errorf("确认卡 %v %v", row, ok)
	}
	if _, ok := boostRow(map[string]string{}); ok {
		t.Error("没带 --boost 不出这一行")
	}
	p := ss.withBoost(map[string]any{"idol": "x"})
	if p["boost"] != "off" || p["idol"] != "x" {
		t.Errorf("再打一把带上选择：%v", p)
	}
}

// 12-06 审查：选拔后直接进本战的开始页（「H.I.F本戦へ」）不应用 --boost，开局页勾上时要提示，确认卡上也写明。
func TestBoostFinalsNotice(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	if err := tt.Click("H.I.F"); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("使用双倍券"); err != nil {
		t.Fatal(err)
	}
	if tt.HasText(boostFinalsNote) {
		t.Errorf("选拔阶段不提示：%q", tt.Texts())
	}
	if err := tt.Click("本战"); err != nil {
		t.Fatal(err)
	}
	if !tt.HasText(boostFinalsNote) {
		t.Errorf("本战勾了双倍券要提示：%q", tt.Texts())
	}
	if err := tt.Click("使用双倍券"); err != nil { // 取消勾选：提示消失
		t.Fatal(err)
	}
	if tt.HasText(boostFinalsNote) {
		t.Errorf("没勾不提示：%q", tt.Texts())
	}
	if row, ok := boostRowFor("hif", map[string]string{"boost": "on", "mode": "main"}); !ok || row[0] != "双倍券" || !strings.Contains(row[1], boostFinalsNote) {
		t.Errorf("本战确认卡 %v %v", row, ok)
	}
	if row, ok := boostRowFor("hif", map[string]string{"boost": "on", "mode": "qualify"}); !ok || row != [2]string{"双倍券", "使用"} {
		t.Errorf("选拔确认卡 %v %v", row, ok)
	}
}

// 12-06 审查：「再打一把」选项上写明这一局用不用双倍券。
func TestReplayOptionShowsBoost(t *testing.T) {
	has := func(tt *ui.Tester, sub string) bool {
		for _, x := range tt.Texts() {
			if strings.Contains(x, "按上次的设置新开一局") && strings.Contains(x, sub) {
				return true
			}
		}
		return false
	}
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := produceDialog(t, h, p)
	if !has(tt, "不用双倍券") {
		t.Errorf("缺省不用：%q", tt.Texts())
	}
	on := true
	ss := searchState{boost: &on}
	ss.load(h)
	ss.boost = &on
	ss.save()
	tt = produceDialog(t, h, New())
	if !has(tt, "使用双倍券") || has(tt, "不用双倍券") {
		t.Errorf("存了「用」：%q", tt.Texts())
	}
}
