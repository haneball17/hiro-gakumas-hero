package start

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 开局页「活动模式」（12-10，12-14 起初 / N.I.A 也有）：H.I.F / 初 / N.I.A 新开一局时出现，偶像之路 / 日常没有；
// 缺省不勾 = --event off（普通模式），勾上 = --event on，记下来下次照旧。
func TestEventCheckboxForProduceNewAndPersists(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	for _, mode := range []string{"初", "N.I.A"} {
		if err := tt.Click(mode); err != nil {
			t.Fatal(err)
		}
		if !tt.HasText(eventLabel) {
			t.Fatalf("%s 新开一局要有「活动模式」：%q", mode, tt.Texts())
		}
	}
	for _, mode := range []string{"偶像之路", "日常"} {
		if err := tt.Click(mode); err != nil {
			t.Fatal(err)
		}
		if tt.HasText(eventLabel) {
			t.Fatalf("%s 没有活动模式开关：%q", mode, tt.Texts())
		}
	}
	if err := tt.Click("H.I.F"); err != nil {
		t.Fatal(err)
	}
	if !tt.HasText(eventLabel) {
		t.Fatalf("H.I.F 新开一局要有「活动模式」：%q", tt.Texts())
	}
	if err := tt.Click("篠澤広"); err != nil {
		t.Fatalf("偶像列表：%v %q", err, tt.Texts())
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "--event off") {
		t.Fatalf("没勾要发 --event off（普通模式）：%v", h.RunArgs_)
	}
	if err := tt.Click(eventLabel); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 2 || !strings.Contains(strings.Join(h.RunArgs_[1], " "), "--event on") {
		t.Fatalf("勾上要发 --event on：%v", h.RunArgs_)
	}
	ss := searchState{}
	ss.load(h)
	if !ss.useEvent() {
		t.Errorf("「活动模式」要存下来：%+v", ss)
	}
	if err := tt.Click("接着游戏里正在进行的培育"); err != nil {
		t.Fatal(err)
	}
	if tt.HasText(eventLabel) {
		t.Error("接着打不选活动模式")
	}
}

// 本战勾了活动模式：提示只能用活动模式的选拔回忆；确认卡写明模式。
func TestEventFinalsNoticeAndRow(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 760)
	if err := tt.Click("H.I.F"); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click(eventLabel); err != nil {
		t.Fatal(err)
	}
	if tt.HasText(eventFinalsNote) {
		t.Errorf("选拔阶段不提示：%q", tt.Texts())
	}
	if err := tt.Click("本战"); err != nil {
		t.Fatal(err)
	}
	if !tt.HasText(eventFinalsNote) {
		t.Errorf("本战勾了活动模式要提示：%q", tt.Texts())
	}
	for _, c := range []struct {
		flags map[string]string
		want  string
	}{
		{map[string]string{"event": "on", "mode": "qualify"}, "活动模式"},
		{map[string]string{"event": "on", "mode": "main"}, "活动模式（" + eventFinalsNote + "；" + eventFollowNote + "）"},
		{map[string]string{"event": "off"}, "普通模式"},
		{map[string]string{"event": "off", "mode": "main"}, "普通模式（" + eventFollowNote + "）"},
	} {
		if row, ok := eventRow("hif", c.flags); !ok || row != [2]string{"模式", c.want} {
			t.Errorf("确认卡 %v：%v %v", c.flags, row, ok)
		}
	}
	// 初 / N.I.A（12-14）：也出这一行，不带 H.I.F 本战的提示
	for _, kind := range []string{"hajime", "nia"} {
		if row, ok := eventRow(kind, map[string]string{"event": "on", "mode": "main"}); !ok || row != [2]string{"模式", "活动模式"} {
			t.Errorf("%s 确认卡：%v %v", kind, row, ok)
		}
		if row, ok := eventRow(kind, map[string]string{"event": "off"}); !ok || row != [2]string{"模式", "普通模式"} {
			t.Errorf("%s 确认卡：%v %v", kind, row, ok)
		}
	}
	for _, c := range []struct {
		kind  string
		flags map[string]string
	}{
		{"hif", map[string]string{}},
		{"tower", map[string]string{"event": "on"}},
		{"nia", map[string]string{"event": "on", "command": "resume"}},
		{"hif", map[string]string{"event": "on", "command": "resume"}},
	} {
		if _, ok := eventRow(c.kind, c.flags); ok {
			t.Errorf("%s %v 不出这一行", c.kind, c.flags)
		}
	}
}

// 首页「再打一把」H.I.F / 初：按现在的「活动模式」选择开（不看上次那局的），选项上写明（12-14 起初也带 --event）。
func TestReplayHifUsesCurrentEventChoice(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	h.Resp["run status"] = okResult(`{"current":null,"recent":[
		{"id":"h1","kind":"hif","state":"done","started_at":1764000000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"new","mode":"qualify","event":"off"}},
		{"id":"j1","kind":"hajime","state":"done","started_at":1763900000,"params":{"idol":"i_card-skin-ttmr-3-0012","command":"new"}}]}`)
	on := true
	ss := searchState{}
	ss.load(h)
	ss.event = &on
	ss.save()
	tt := produceDialog(t, h, p)
	found := false
	for _, x := range tt.Texts() {
		if strings.Contains(x, "按上次的设置新开一局") && strings.Contains(x, "活动模式") {
			found = true
		}
	}
	if !found {
		t.Errorf("H.I.F 再打一把要写明活动模式：%q", tt.Texts())
	}
	pickAndStart(t, tt, "再打一把 H.I.F · 月村手毬", "再打一把")
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "--event on") {
		t.Fatalf("按现在的选择发 --event on：%v", h.RunArgs_)
	}
	tt = produceDialog(t, h, New())
	pickAndStart(t, tt, "再打一把 初 · 月村手毬", "再打一把")
	if len(h.RunArgs_) != 2 || !strings.Contains(strings.Join(h.RunArgs_[1], " "), "--event on") {
		t.Fatalf("初也按现在的选择发 --event on：%v", h.RunArgs_)
	}
}

// H.I.F / 初 / N.I.A：不勾 = --event off，勾上 = --event on；偶像之路 / 日常永远不带。
func TestEventArgsForKinds(t *testing.T) {
	ss := searchState{}
	for _, k := range []string{"tower", "daily"} {
		if a := ss.eventArgsFor(k); a != nil {
			t.Errorf("%s 不带：%v", k, a)
		}
	}
	for _, k := range []string{"hif", "hajime", "nia"} {
		if a := ss.eventArgsFor(k); strings.Join(a, " ") != "--event off" {
			t.Errorf("%s 不勾 = off：%v", k, a)
		}
	}
	on := true
	ss.event = &on
	for _, k := range []string{"hif", "hajime", "nia"} {
		if a := ss.eventArgsFor(k); strings.Join(a, " ") != "--event on" {
			t.Errorf("%s 勾上 = on：%v", k, a)
		}
	}
	for _, k := range []string{"tower", "daily"} {
		if a := ss.eventArgsFor(k); a != nil {
			t.Errorf("%s 勾上也不带：%v", k, a)
		}
	}
	off := false
	ss.event = &off
	if p := ss.withEvent("hajime", map[string]any{"event": "on", "idol": "x"}); p["event"] != "off" || p["idol"] != "x" {
		t.Errorf("再打一把初、现在不勾：off（不看上次的）：%v", p)
	}
	if p := ss.withEvent("tower", map[string]any{"event": "on"}); p["event"] != nil {
		t.Errorf("偶像之路不带 event：%v", p)
	}
	if p := ss.withEvent("hif", map[string]any{"event": "on"}); p["event"] != "off" {
		t.Errorf("再打一把 H.I.F、现在不勾：off：%v", p)
	}
}
