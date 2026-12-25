package extplugin

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// 12-07 用户定：GKMS 育成插件随初星助手发布、默认启用，插件 tab 里是「内置」卡（和独立考试引擎一样）。

func TestGkmsCardStatus(t *testing.T) {
	home := t.TempDir()
	m := &Manager{Home: home, findGkms: func() string { return "" }}
	if e := m.gkmsEntry(); !e.builtin || e.Category != "produce" || !strings.Contains(e.status, "没装 GKMS") {
		t.Fatalf("没装 GKMS 时：%+v", e)
	}
	m.findGkms = func() string { return "/opt/GKMS" }
	if e := m.gkmsEntry(); e.status != "已开启" {
		t.Fatalf("装了、没关时应开着：%q", e.status)
	}
	if err := os.WriteFile(filepath.Join(home, "settings.json"), []byte(`{"gkms_off":true}`), 0o644); err != nil {
		t.Fatal(err)
	}
	if e := m.gkmsEntry(); !strings.Contains(e.status, "关掉") {
		t.Fatalf("设置里关了：%q", e.status)
	}
}

func TestEngineCardStatus(t *testing.T) {
	home := t.TempDir()
	m := &Manager{Home: home}
	if e := m.engineEntry(); e.status != "未开启" {
		t.Fatalf("缺省关：%q", e.status)
	}
	if err := os.WriteFile(filepath.Join(home, "settings.json"), []byte(`{"exam_engine_gakumas":true}`), 0o644); err != nil {
		t.Fatal(err)
	}
	if e := m.engineEntry(); e.status != "已开启" || !strings.Contains(e.Description, "缺省只用画面上看得到的信息") {
		t.Fatalf("开了引擎：%+v", e)
	}
}

func TestGkmsHomeFindsInstall(t *testing.T) {
	root := t.TempDir()
	for _, f := range []string{"hajime_route.py", "nia_route.py", "pickv.py"} {
		p := filepath.Join(root, "GakumasCLI", "produce", f)
		_ = os.MkdirAll(filepath.Dir(p), 0o755)
		_ = os.WriteFile(p, nil, 0o644)
	}
	t.Setenv("HIRO_GKMS_HOME", root)
	if got := gkmsHome(); got != "" {
		t.Fatalf("缺主数据目录不算装好：%q", got)
	}
	_ = os.MkdirAll(filepath.Join(root, "GakumasCLI", "ro", "master", "tables"), 0o755)
	if got := gkmsHome(); got != root {
		t.Fatalf("应找到 %q，得到 %q", root, got)
	}
}

func TestBuiltinCardsInTabAndReservedIDs(t *testing.T) {
	m := &Manager{Home: t.TempDir(), findGkms: func() string { return "" }}
	var ids []string
	for _, e := range m.tabEntries(MarketState{}) {
		ids = append(ids, e.ID)
	}
	if len(ids) < 2 || ids[0] != EngineID || ids[1] != GkmsID {
		t.Fatalf("官方组前两张应是考试引擎、GKMS 内置卡：%v", ids)
	}
	dir := t.TempDir()
	for _, id := range []string{"usage", "builtin", "gkms"} {
		writeManifest(t, dir, map[string]any{"id": id, "name": "x", "command": []string{"x"}})
		if _, err := LoadManifest(dir); err == nil {
			t.Errorf("外部插件不能叫 %q（保留 id）", id)
		}
	}
}

func TestGkmsOverridesListed(t *testing.T) {
	home := t.TempDir()
	m := &Manager{Home: home}
	raw := `{"produce":{"SELECT_CARD":"builtin"},"produce.hajime":{"ACTION_SELECT":"other"}}`
	if err := os.WriteFile(filepath.Join(home, "strategy.json"), []byte(raw), 0o644); err != nil {
		t.Fatal(err)
	}
	got := strings.Join(m.gkmsOverrides(), "；")
	if !strings.Contains(got, "写了用内置") || !strings.Contains(got, "由「other」接管") {
		t.Fatalf("要写出被盖掉的页面：%s", got)
	}
}
