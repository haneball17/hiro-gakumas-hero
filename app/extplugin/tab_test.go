package extplugin

import (
	"context"
	"os"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 插件 tab（设计稿第 4 节）：市场分官方 / 社区、搜索、分类、详情、打局时禁用、连不上用缓存。

func tabTester(m *Manager, h *plugintest.Host) *ui.Tester {
	p := m.TabPlugin()
	return ui.NewTester(func(c *ui.Context) {
		ui.Scroll(c).Fill().Padding(16, 20).Children(func() { p.Page(c, h, "") })
	}, 1280, 1400)
}

func tabMarket(t *testing.T) (*fakeMarketPkgs, *Manager) {
	t.Helper()
	t.Setenv("EXTPLUGIN_FAKE", "1")
	mk := &fakeMarketPkgs{}
	mk.put(t, marketManifest("1.0.0"))
	exe, _ := os.Executable()
	mk.put(t, map[string]any{"id": "hif-advisor", "name": "HIF 出牌", "version": "2.0.0", "command": []string{exe},
		"description": "H.I.F 考试专用出牌", "contributes": map[string]any{"advisors": []any{map[string]any{"kind": "exam_advisor", "modes": []string{"hif"}}}}})
	mk.edit("hif-advisor", func(e *MarketEntry) {
		e.Tier, e.Category, e.Author, e.Description = "official", "exam", "matto", "H.I.F 考试专用出牌"
		e.Rating.Avg, e.Rating.Count, e.Downloads = 4.6, 23, 1234
	})
	mk.edit("mk-demo", func(e *MarketEntry) { e.Description = "示例工具" })
	mk.serve(t)
	m := &Manager{Home: t.TempDir(), Reg: (&pluginRegistry{}).r()}
	m.Load()
	t.Cleanup(m.Close)
	if err := m.RefreshMarket(context.Background()); err != nil {
		t.Fatal(err)
	}
	return mk, m
}

func TestPluginTabListSearchDetail(t *testing.T) {
	_, m := tabMarket(t)
	h := plugintest.New(nil)
	tt := tabTester(m, h)
	tt.Frame()
	for _, s := range []string{"插件", "市场", "已安装 · 0", "官方", "社区", "HIF 出牌", "市场示例", "考试出牌引擎", "内置", "★ 4.6（23）", "下载 1.2k"} {
		if !tt.HasText(s) {
			t.Fatalf("没画出 %q：%q", s, tt.Texts())
		}
	}
	// 搜索：按作者 / 简介 / id 本地过滤
	clickInput(t, tt, "搜索插件（名称、作者、简介）")
	tt.Type("示例")
	tt.Frame()
	if tt.HasText("HIF 出牌") || !tt.HasText("市场示例") {
		t.Fatalf("搜索没过滤：%q", tt.Texts())
	}
	m.tab.query = ""
	// 分类：考试出牌只剩 HIF 出牌和内置引擎
	click(t, tt, "考试出牌")
	if tt.HasText("市场示例") || !tt.HasText("HIF 出牌") || !tt.HasText("考试出牌引擎") {
		t.Fatalf("分类没过滤：%q", tt.Texts())
	}
	// 详情：评分、下载、README、去网页评分、权限与接管
	if err := tt.Click("HIF 出牌"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	for _, s := range []string{"matto", "HIF 出牌的说明正文", "去 gakumas.wiki 评分", "说明", "权限与接管", "版本", "需要版本"} {
		if !tt.HasText(s) {
			t.Fatalf("详情没画出 %q：%q", s, tt.Texts())
		}
	}
	click(t, tt, "权限与接管")
	if !tt.HasText("考试出牌 · H.I.F") {
		t.Fatalf("没列接管的决策点：%q", tt.Texts())
	}
	click(t, tt, "技术详情") // 插件 id、原始命令收在折叠里
	if !tt.HasText("插件 id：hif-advisor") {
		t.Fatalf("技术详情里没有插件 id：%q", tt.Texts())
	}
	click(t, tt, "版本")
	if !tt.HasText("第一版") {
		t.Fatalf("没列审核过的版本：%q", tt.Texts())
	}
	// 安装：从市场装上，切到已安装栏能看到
	click(t, tt, "安装")
	if _, ok := m.Source("hif-advisor"); !ok {
		t.Fatalf("没装上：%q", tt.Texts())
	}
	if !tt.HasText("已安装 · 1") {
		t.Fatalf("已安装计数没变：%q", tt.Texts())
	}
}

func TestPluginTabLiveAndOffline(t *testing.T) {
	_, m := tabMarket(t)
	h := plugintest.New(nil)
	h.Live = "j1"
	tt := tabTester(m, h)
	tt.Frame()
	if !tt.HasText("正在打局，打完再改") {
		t.Fatalf("打局时没写提示：%q", tt.Texts())
	}
	if err := tt.Click("HIF 出牌"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if a, ok := tt.AccessByRole(ui.RoleButton, "安装"); !ok || !a.Disabled {
		t.Fatalf("打局时安装按钮应禁用：%+v %v", a, ok)
	}
	// 连不上：显示缓存 + 标题栏提示
	t.Setenv("HIRO_MARKET_API", "http://127.0.0.1:1/api/plugins")
	_ = m.RefreshMarket(context.Background())
	h.Live = ""
	tt.Frame()
	if !tt.HasText("HIF 出牌") || !hasPrefix(tt.Texts(), "市场暂时连不上") {
		t.Fatalf("连不上时应显示缓存和提示：%q", tt.Texts())
	}
}

func hasPrefix(texts []string, p string) bool {
	for _, s := range texts {
		if strings.HasPrefix(s, p) {
			return true
		}
	}
	return false
}

// clickInput 按占位文字点输入框（占位文字 Tester.Click 找不到）
func clickInput(t *testing.T, tt *ui.Tester, placeholder string) {
	t.Helper()
	for _, a := range tt.AccessAll() {
		if a.Placeholder == placeholder {
			tt.ClickAt(a.Bounds.X+a.Bounds.W/2, a.Bounds.Y+a.Bounds.H/2)
			tt.Frame()
			return
		}
	}
	t.Fatalf("没有占位文字是 %q 的输入框", placeholder)
}
