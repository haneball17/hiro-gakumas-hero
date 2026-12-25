package extplugin

import (
	"context"
	"image/png"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// TestPreviewPluginTab 画插件 tab 的几种状态给界面验收用（设了 HIRO_PREVIEW_OUT 才画，PNG 不进仓库）：
// 已安装栏的接管开关、换接管的确认、卸载时问 strategy.json、打局中、市场连不上。插件是 examples/advisor-plugin。
//
//	HIRO_PREVIEW_OUT=../../.temp/plugin-tab go test -run TestPreviewPluginTab ./extplugin/
func TestPreviewPluginTab(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	_ = os.MkdirAll(out, 0o755)
	t.Setenv("EXTPLUGIN_FAKE", "1")
	mk, _ := tabMarket(t) // 假市场：HIF 出牌（官方）+ 市场示例（社区）
	_ = mk
	home := t.TempDir()
	m := &Manager{Home: home, Reg: (&pluginRegistry{}).r(), AppVersion: "0.2.0"}
	m.Load()
	defer m.Close()
	if err := m.RefreshMarket(context.Background()); err != nil {
		t.Fatal(err)
	}
	if _, err := m.Install(filepath.Join("..", "..", "examples", "advisor-plugin")); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("example-advisor"); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(filepath.Join(home, "strategy.json"), []byte(`{"version":1,"exam.hif":"gakumas_engine_pro","idols":{"shro":{"exam.nia":"other"}}}`), 0o644)
	h := plugintest.New(nil)
	p := m.TabPlugin()
	route := "installed"
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Column(c).Fill().Background(kit.Bg).Children(func() {
			ui.Scroll(c).Grow(1).Padding(kit.S5, kit.S7).Gap(kit.S4).Children(func() { p.Page(c, h, route) })
		})
	}, 1280, 800)
	tt.SetScale(2)
	shot := func(name string) {
		tt.Frame()
		tt.Frame()
		f, err := os.Create(filepath.Join(out, name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, tt.Image()); err != nil {
			t.Fatal(err)
		}
	}
	// 滚轮滚动要推进时钟才滑到位（Wheel 的说明）；找不到要滚到的字直接失败，不存一张没对准的图
	scrollTo := func(text string) {
		t.Helper()
		r, ok := tt.Find(text)
		if !ok {
			t.Fatalf("预览找不到 %q：%q", text, tt.Texts())
		}
		tt.Wheel(640, 400, 0, r.Y-200)
		tt.Advance(time.Second)
		tt.Frame()
	}
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatalf("%v；屏上：%q", err, tt.Texts())
		}
	}
	scrollTo("接管")
	shot("tab-installed-toggles")
	must(tt.Click("考试出牌 · H.I.F"))
	tt.Frame()
	scrollTo("接管")
	shot("tab-confirm-takeover")
	must(plugintest.ClickButton(tt, "不换"))
	must(tt.Click("考试出牌 · N.I.A"))
	tt.Frame()
	must(plugintest.ClickButton(tt, "卸载"))
	tt.Frame()
	scrollTo("卸载并去掉设置")
	shot("tab-uninstall-ask")
	must(plugintest.ClickButton(tt, "取消"))
	// 打局中：市场栏选中一个插件
	route = "market"
	h.Live = "j1"
	tt.Frame()
	must(tt.Click("HIF 出牌"))
	tt.Wheel(640, 400, 0, -5000)
	tt.Advance(time.Second)
	shot("tab-live")
	// 市场连不上：显示缓存
	h.Live = ""
	t.Setenv("HIRO_MARKET_API", "http://127.0.0.1:1/api/plugins")
	_ = m.RefreshMarket(context.Background())
	shot("tab-offline")
}
