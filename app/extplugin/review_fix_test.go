package extplugin

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 插件市场终审修复（客户端）。

// serverManifest 是服务器 server/plugins_upload.go 的 pluginManifest 会回的字段（目录里的摘要），用它解析，免得测试替身比真服务器给得多
func serverManifest(t *testing.T, raw string) MarketManifest {
	t.Helper()
	var full map[string]any
	_ = json.Unmarshal([]byte(raw), &full)
	keep := map[string]any{}
	for _, k := range []string{"id", "name", "version", "description", "category", "uses_hidden", "acts", "command", "requires"} {
		if v, ok := full[k]; ok {
			keep[k] = v
		}
	}
	if c, ok := full["contributes"].(map[string]any); ok {
		kc := map[string]any{}
		for _, k := range []string{"advisors", "tools", "context", "panels"} {
			if v, ok := c[k]; ok {
				kc[k] = v
			}
		}
		keep["contributes"] = kc
	}
	b, _ := json.Marshal(keep)
	var mm MarketManifest
	if err := json.Unmarshal(b, &mm); err != nil {
		t.Fatal(err)
	}
	return mm
}

func TestMarketUpdateUsesCatalogPermissions(t *testing.T) {
	exe, _ := os.Executable()
	dir := t.TempDir()
	writeManifest(t, dir, map[string]any{"id": "mk", "name": "m", "version": "1.0.0", "command": []string{exe}, "acts": []string{"run start daily"}})
	cur, err := LoadManifest(dir)
	if err != nil {
		t.Fatal(err)
	}
	ap := approvalFor(cur)
	m := &Manager{}
	set := func(raw string) {
		e := MarketEntry{ID: "mk", Version: "1.1.0", Manifest: serverManifest(t, raw)}
		m.market.Plugins = []MarketEntry{e}
	}
	b, _ := json.Marshal(exe)
	set(`{"id":"mk","name":"m","version":"1.1.0","command":[` + string(b) + `],"acts":["run start daily"]}`)
	if u, ok := m.marketUpdate(Source{Type: SourceMarket}, cur, &ap, ""); !ok || len(u.DropActs) != 0 || u.Reapprove {
		t.Fatalf("acts 没变不该报去掉操作、要重新同意：%+v", u)
	}
	set(`{"id":"mk","name":"m","version":"1.1.0","command":["other"],"acts":["run start daily","run start hajime"],"contributes":{"tools":[{"name":"x"}],"context":true}}`)
	u, _ := m.marketUpdate(Source{Type: SourceMarket}, cur, &ap, "")
	if !slices.Equal(u.AddActs, []string{"run start hajime"}) || !u.NewTools || !u.NewContext || !u.NewCommand || !u.Reapprove {
		t.Fatalf("目录里的权限变化要报全：%+v", u)
	}
}

func TestTabShowsCatalogPermissionsBeforeInstall(t *testing.T) {
	e := tabEntry{MarketEntry: MarketEntry{ID: "mk", Manifest: serverManifest(t,
		`{"id":"mk","acts":["run start daily"],"command":["python","a.py"],"contributes":{"tools":[{"name":"x"}],"context":true}}`)}}
	man := e.Manifest.asManifest()
	got := strings.Join(permLines(man), "；")
	for _, want := range []string{"1 种游戏操作", "AI 助手加 1 个工具", "能读你和 AI 助手的对话", "运行它自己的程序"} {
		if !strings.Contains(got, want) {
			t.Fatalf("没装时也要按目录显示权限（缺 %q）：%s", want, got)
		}
	}
	tech := strings.Join(techLines(e.ID, man), "；") // 原始的操作名和命令收在「技术详情」里
	for _, want := range []string{"run start daily", "python a.py", "插件 id：mk"} {
		if !strings.Contains(tech, want) {
			t.Fatalf("技术详情缺 %q：%s", want, tech)
		}
	}
}

func TestUIPluginEnvHasRole(t *testing.T) {
	if !slices.Contains(pluginEnv(t.TempDir(), "x"), "HIRO_PLUGIN_ROLE=ui") {
		t.Fatal("初星助手起的界面插件进程要带 HIRO_PLUGIN_ROLE=ui（hiro 起的是 advisor），同时声明面板和接管的插件靠它分辨")
	}
}

func TestWholeModeToggleAsksWhenSomePagesBelongToOthers(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	exe, _ := os.Executable()
	src := t.TempDir()
	writeManifest(t, src, map[string]any{"id": "adv", "name": "出牌", "version": "1.0.0", "command": []string{exe},
		"contributes": map[string]any{"advisors": []any{map[string]any{"kind": "produce_advisor", "modes": []string{"hif"}}}}})
	home := t.TempDir()
	m := &Manager{Home: home, Reg: (&pluginRegistry{}).r()}
	m.Load()
	defer m.Close()
	if _, err := m.Install(src); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("adv"); err != nil {
		t.Fatal(err)
	}
	// 第一页没人管、相談归 other：整模式开关的 ownerIn 是空的，原来直接覆盖 other 的页
	if err := os.WriteFile(filepath.Join(home, "strategy.json"), []byte(`{"version":1,"produce.hif":{"CONSULT":"other"}}`), 0o644); err != nil {
		t.Fatal(err)
	}
	h := plugintest.New(nil)
	p := m.TabPlugin()
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Scroll(c).Fill().Padding(16, 20).Children(func() { p.Page(c, h, "installed") })
	}, 1280, 2400)
	tt.Frame()
	if err := tt.Click("育成 · H.I.F"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !hasPrefix(tt.Texts(), "现在由「other」接管") {
		t.Fatalf("有页面归别的插件时要先问：%q", tt.Texts())
	}
	b, _ := os.ReadFile(filepath.Join(home, "strategy.json"))
	if !strings.Contains(string(b), `"CONSULT":"other"`) && !strings.Contains(string(b), `"CONSULT": "other"`) {
		t.Fatalf("没确认就覆盖了别人的页：%s", b)
	}
}
