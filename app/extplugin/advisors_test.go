package extplugin

import (
	"os"
	"strings"
	"testing"
)

// plugin.json 新字段（设计稿第 6 节）：advisors / uses_hidden / category 的校验，同意范围和权限变化。

func advManifest(t *testing.T, extra map[string]any) (*Manifest, error) {
	t.Helper()
	exe, _ := os.Executable()
	m := map[string]any{"id": "adv", "name": "出牌", "version": "1.0.0", "command": []string{exe}}
	for k, v := range extra {
		m[k] = v
	}
	dir := t.TempDir()
	writeManifest(t, dir, m)
	return LoadManifest(dir)
}

func advs(a ...map[string]any) map[string]any {
	list := make([]any, len(a))
	for i := range a {
		list[i] = a[i]
	}
	return map[string]any{"contributes": map[string]any{"advisors": list}}
}

func TestManifestAdvisorsValidation(t *testing.T) {
	m, err := advManifest(t, map[string]any{"description": "一句话", "author": "alice", "category": "exam", "uses_hidden": true,
		"contributes": map[string]any{"advisors": []any{
			map[string]any{"kind": "exam_advisor", "modes": []string{"hif", "nia"}},
			map[string]any{"kind": "produce_advisor", "modes": []string{"hif"}, "pages": []string{"ACTION_SELECT", "CONSULT"}},
			map[string]any{"kind": "observation_source", "trust": "save", "pages": []string{"HIF_EXAM"}},
		}}})
	if err != nil {
		t.Fatal(err)
	}
	if m.Description != "一句话" || m.Author != "alice" || m.Category != "exam" || !m.UsesHidden || len(m.Contributes.Advisors) != 3 {
		t.Fatalf("新字段没读出来：%+v", m)
	}
	for name, extra := range map[string]map[string]any{
		"不认识的种类":    advs(map[string]any{"kind": "magic"}),
		"同种类两项":     advs(map[string]any{"kind": "exam_advisor"}, map[string]any{"kind": "exam_advisor", "modes": []string{"hif"}}),
		"不认识的模式":    advs(map[string]any{"kind": "exam_advisor", "modes": []string{"xyz"}}),
		"育成页面不在表里":  advs(map[string]any{"kind": "produce_advisor", "pages": []string{"NOPE"}}),
		"数据来源用育成页":  advs(map[string]any{"kind": "observation_source", "pages": []string{"TOWER_RETRY"}}),
		"trust 不认识": advs(map[string]any{"kind": "observation_source", "trust": "god", "pages": []string{"HIF_EXAM"}}),
		"分类不认识":     {"category": "games"},
	} {
		if _, err := advManifest(t, extra); err == nil {
			t.Errorf("%s 应报错", name)
		}
	}
}

func TestApprovalCoversAdvisors(t *testing.T) {
	base, err := advManifest(t, advs(map[string]any{"kind": "exam_advisor", "modes": []string{"hif"}}))
	if err != nil {
		t.Fatal(err)
	}
	ap := approvalFor(base)
	if !ap.Covers(base) {
		t.Fatal("同一份清单应管得住")
	}
	check := func(name string, extra map[string]any, covered bool, change string) {
		t.Helper()
		next, err := advManifest(t, extra)
		if err != nil {
			t.Fatal(err)
		}
		if got := ap.Covers(next); got != covered {
			t.Errorf("%s：Covers=%v，应 %v", name, got, covered)
		}
		lines := strings.Join(advisorChanges(ap, next.Contributes.Advisors, next.UsesHidden), "；")
		if change != "" && !strings.Contains(lines, change) || change == "" && lines != "" {
			t.Errorf("%s：权限变化 %q，应含 %q", name, lines, change)
		}
	}
	check("去掉接管", map[string]any{}, true, "")
	check("新增模式", advs(map[string]any{"kind": "exam_advisor", "modes": []string{"hif", "nia"}}), false, "新增接管：考试出牌 · N.I.A")
	check("新增种类", advs(map[string]any{"kind": "exam_advisor", "modes": []string{"hif"}},
		map[string]any{"kind": "produce_advisor", "modes": []string{"hif"}, "pages": []string{"CONSULT"}}), false, "新增接管：育成 · H.I.F · 相谈")
	check("开始用隐藏信息", map[string]any{"uses_hidden": true, "contributes": map[string]any{"advisors": []any{
		map[string]any{"kind": "exam_advisor", "modes": []string{"hif"}}}}}, false, "开始使用隐藏信息")
	// 老同意记录（没有 Advisors）对不接管的清单照样管得住
	plain, _ := advManifest(t, map[string]any{})
	old := approvalFor(plain)
	old.Advisors = nil
	if !old.Covers(plain) {
		t.Error("没有接管的插件不该因为新字段要重新同意")
	}
}

func TestUpdateInfoListsAdvisorChanges(t *testing.T) {
	cur, _ := advManifest(t, advs(map[string]any{"kind": "exam_advisor", "modes": []string{"hif"}}))
	ap := approvalFor(cur)
	m := &Manager{}
	var e MarketEntry
	e.ID, e.Version = cur.ID, "2.0.0"
	e.Manifest.Contributes.Advisors = []AdvisorDecl{{Kind: "exam_advisor", Modes: []string{"hif", "hajime"}}}
	m.market.Plugins = []MarketEntry{e}
	u, ok := m.marketUpdate(Source{Type: SourceMarket}, cur, &ap, "")
	if !ok || !u.Reapprove || !strings.Contains(strings.Join(permChanges(u), "；"), "新增接管：考试出牌 · 初") {
		t.Fatalf("更新提示没写新增接管：%+v %v", u, permChanges(u))
	}
}
