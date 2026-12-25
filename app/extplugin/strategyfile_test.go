package extplugin

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// advisors.json（8.1）只列能用的策略插件；决策点开关（第 7 节）只动目标键。

func readAdvisorsJSON(t *testing.T, home string) []map[string]any {
	t.Helper()
	var f struct {
		Plugins []map[string]any `json:"plugins"`
	}
	b, err := os.ReadFile(filepath.Join(home, "plugins", "advisors.json"))
	if err != nil {
		return nil
	}
	if err := json.Unmarshal(b, &f); err != nil {
		t.Fatal(err)
	}
	return f.Plugins
}

func installAdvisor(t *testing.T) (*Manager, string) {
	t.Helper()
	t.Setenv("EXTPLUGIN_FAKE", "1")
	exe, _ := os.Executable()
	src := t.TempDir()
	writeManifest(t, src, map[string]any{"id": "adv", "name": "出牌", "version": "1.0.0", "command": []string{exe},
		"uses_hidden": true, "contributes": map[string]any{"advisors": []any{
			map[string]any{"kind": "exam_advisor", "modes": []string{"hif", "nia"}},
			map[string]any{"kind": "produce_advisor", "modes": []string{"hif"}, "pages": []string{"CONSULT"}},
			map[string]any{"kind": "observation_source", "trust": "save", "pages": []string{"HIF_EXAM"}}}}})
	home := t.TempDir()
	m := &Manager{Home: home, Reg: (&pluginRegistry{}).r()}
	m.Load()
	t.Cleanup(m.Close)
	if _, err := m.Install(src); err != nil {
		t.Fatal(err)
	}
	return m, home
}

func TestAdvisorsJSONOnlyApproved(t *testing.T) {
	m, home := installAdvisor(t)
	if ps := readAdvisorsJSON(t, home); len(ps) != 0 {
		t.Fatalf("没同意就进了 advisors.json：%v", ps)
	}
	if err := m.Approve("adv"); err != nil {
		t.Fatal(err)
	}
	ps := readAdvisorsJSON(t, home)
	if len(ps) != 1 || ps[0]["id"] != "adv" || ps[0]["version"] != "1.0.0" || ps[0]["source"] != "local" ||
		ps[0]["uses_hidden"] != true || ps[0]["dir"] == "" || len(ps[0]["advisors"].([]any)) != 3 || ps[0]["command"] == nil {
		t.Fatalf("advisors.json 内容不对：%v", ps)
	}
	if err := m.Remove("adv"); err != nil {
		t.Fatal(err)
	}
	if ps := readAdvisorsJSON(t, home); len(ps) != 0 {
		t.Fatalf("卸载后还在 advisors.json：%v", ps)
	}
}

func TestStrategyToggleTouchesOnlyTargetKeys(t *testing.T) {
	m, home := installAdvisor(t)
	if err := m.Approve("adv"); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, "strategy.json")
	orig := `{"version":1,"exam.hif":"other","produce.hif":{"ACTION_SELECT":"x"},"options":{"other":{"a":1}},` +
		`"idols":{"shro":{"exam.nia":"y"}},"timeouts":{"other":5}}`
	if err := os.WriteFile(path, []byte(orig), 0o644); err != nil {
		t.Fatal(err)
	}
	read := func() map[string]any {
		var d map[string]any
		b, _ := os.ReadFile(path)
		if err := json.Unmarshal(b, &d); err != nil {
			t.Fatal(err)
		}
		return d
	}
	if err := m.SetDecisionPoint("adv", "exam_advisor", "nia", "", true); err != nil {
		t.Fatal(err)
	}
	if err := m.SetDecisionPoint("adv", "produce_advisor", "hif", "CONSULT", true); err != nil {
		t.Fatal(err)
	}
	if err := m.SetDecisionPoint("adv", "observation_source", "", "", true); err != nil {
		t.Fatal(err)
	}
	d := read()
	ph := d["produce.hif"].(map[string]any)
	if d["exam.nia"] != "adv" || d["exam.hif"] != "other" || ph["CONSULT"] != "adv" || ph["ACTION_SELECT"] != "x" ||
		len(d["sources"].([]any)) != 1 || d["options"] == nil || d["timeouts"] == nil || d["idols"] == nil {
		t.Fatalf("开关写错了：%v", d)
	}
	if b, err := os.ReadFile(path + ".bak"); err != nil || string(b) != orig {
		t.Fatalf("第一次写之前要备份原文件：%v %q", err, b)
	}
	if owner, _ := m.DecisionOwner("exam_advisor", "hif", ""); owner != "other" {
		t.Fatalf("hif 现在归 other，得 %q", owner)
	}
	if !m.IdolOverride("exam_advisor", "nia", "") {
		t.Fatal("偶像层有 exam.nia 覆盖，应提示")
	}
	// 关：只删值是自己的键；别人接管的不动
	_ = m.SetDecisionPoint("adv", "exam_advisor", "hif", "", false)
	_ = m.SetDecisionPoint("adv", "exam_advisor", "nia", "", false)
	_ = m.SetDecisionPoint("adv", "observation_source", "", "", false)
	d = read()
	if d["exam.hif"] != "other" || d["exam.nia"] != nil || len(d["sources"].([]any)) != 0 {
		t.Fatalf("关的时候动了别人的键：%v", d)
	}
	// 读不出来的文件：不覆盖，报错
	if err := os.WriteFile(path, []byte("{坏了"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := m.SetDecisionPoint("adv", "exam_advisor", "nia", "", true); err == nil {
		t.Fatal("坏文件应报错")
	}
	if b, _ := os.ReadFile(path); string(b) != "{坏了" {
		t.Fatal("坏文件被覆盖了")
	}
}

func TestPluginTabDecisionToggles(t *testing.T) {
	m, home := installAdvisor(t)
	if err := m.Approve("adv"); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, "strategy.json")
	if err := os.WriteFile(path, []byte(`{"version":1,"exam.hif":"other"}`), 0o644); err != nil {
		t.Fatal(err)
	}
	h := plugintest.New(nil)
	p := m.TabPlugin()
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Scroll(c).Fill().Padding(16, 20).Children(func() { p.Page(c, h, "installed") })
	}, 1280, 2400)
	tt.Frame()
	for _, s := range []string{"考试出牌 · N.I.A", "考试出牌 · H.I.F", "育成 · H.I.F · 相谈", "数据来源"} {
		if !tt.HasText(s) {
			t.Fatalf("没有开关 %q：%q", s, tt.Texts())
		}
	}
	if err := tt.Click("考试出牌 · N.I.A"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if owner, _ := m.DecisionOwner("exam_advisor", "nia", ""); owner != "adv" {
		t.Fatalf("点开关没写进 strategy.json：%q", owner)
	}
	// 别的插件接管着：先问
	if err := tt.Click("考试出牌 · H.I.F"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if owner, _ := m.DecisionOwner("exam_advisor", "hif", ""); owner != "other" {
		t.Fatal("没确认就换了接管")
	}
	if !hasPrefix(tt.Texts(), "现在由「other」接管") {
		t.Fatalf("没问换不换：%q", tt.Texts())
	}
	click(t, tt, "换成「出牌」")
	if owner, _ := m.DecisionOwner("exam_advisor", "hif", ""); owner != "adv" {
		t.Fatalf("确认后没换：%q", owner)
	}
	// 卸载：问要不要一起去掉 strategy.json 里的设置
	click(t, tt, "卸载")
	if !hasPrefix(tt.Texts(), "「出牌」接管着 ") {
		t.Fatalf("卸载没问要不要去掉接管设置：%q", tt.Texts())
	}
	click(t, tt, "卸载并去掉设置")
	if m.StrategyKeys("adv") != 0 {
		t.Fatal("卸载后 strategy.json 里还有它")
	}
	if owner, _ := m.DecisionOwner("exam_advisor", "nia", ""); owner != "" {
		t.Fatalf("exam.nia 应删掉：%q", owner)
	}
}
