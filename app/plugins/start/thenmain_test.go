package start

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 开局页「打完选拔接着打本战」（12-16）：只在 H.I.F 选拔新开一局时出现；勾上发 --then-main，考试出牌带上本战两场，记下来下次照旧。
func TestThenMainCheckboxForHifQualify(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(plugintest.PageView(p, h, ""), 560, 900)
	if err := tt.Click("H.I.F"); err != nil {
		t.Fatal(err)
	}
	if !tt.HasText(thenMainLabel) {
		t.Fatalf("H.I.F 选拔要有「%s」：%q", thenMainLabel, tt.Texts())
	}
	if err := tt.Click("篠澤広"); err != nil {
		t.Fatalf("偶像列表：%v %q", err, tt.Texts())
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	if len(h.RunArgs_) != 1 || strings.Contains(strings.Join(h.RunArgs_[0], " "), "--then-main") {
		t.Fatalf("没勾不发 --then-main：%v", h.RunArgs_)
	}
	if err := tt.Click(thenMainLabel); err != nil {
		t.Fatal(err)
	}
	if err := tt.Click("开始"); err != nil {
		t.Fatal(err)
	}
	got := strings.Join(h.RunArgs_[1], " ")
	if !strings.Contains(got, "--then-main") || !strings.Contains(got, "r1") || !strings.Contains(got, "r2") {
		t.Fatalf("勾上要发 --then-main，考试出牌带本战（缺省搜索 r1 r2）：%v", got)
	}
	ss := searchState{}
	ss.load(h)
	if !ss.useThenMain() {
		t.Fatal("选择要记下来")
	}
	if err := tt.Click("本战"); err != nil {
		t.Fatal(err)
	}
	if tt.HasText(thenMainLabel) {
		t.Fatalf("本战阶段不显示「%s」：%q", thenMainLabel, tt.Texts())
	}
}

func TestThenMainRow(t *testing.T) {
	if _, ok := thenMainRow("hif", map[string]string{"mode": "qualify"}); ok {
		t.Fatal("没带 --then-main 不写")
	}
	if r, ok := thenMainRow("hif", map[string]string{"mode": "qualify", "then-main": "true"}); !ok || r[0] != "之后" {
		t.Fatalf("带了要写：%v %v", r, ok)
	}
	row, ok := examSearchRow("hif", map[string]string{"mode": "qualify", "then-main": "true", "exam-search": "r1"})
	if !ok || !strings.Contains(row[1], "本战") {
		t.Fatalf("接着打本战时考试出牌那行也写本战两场：%v", row)
	}
}

// 再打一把：then_main 按现在的勾选（不照抄上次任务）；本战任务的内部参数 chained 不带（run start 不认）。
func TestThenMainReplay(t *testing.T) {
	on, off := true, false
	ss := searchState{loaded: true, thenMain: &on}
	got := ss.withThenMain(map[string]any{"mode": "qualify", "then_main": false})
	if got["then_main"] != true {
		t.Fatalf("勾着要带上：%v", got)
	}
	ss.thenMain = &off
	if got := ss.withThenMain(map[string]any{"mode": "qualify", "then_main": true}); got["then_main"] != nil {
		t.Fatalf("没勾不带：%v", got)
	}
	ss.thenMain = &on
	if got := ss.withThenMain(map[string]any{"mode": "main"}); got["then_main"] != nil {
		t.Fatalf("本战不带：%v", got)
	}
	h := host()
	run := replay(plugin.Job{Kind: "hif", Params: map[string]any{"idol": "i_card-hski-3-001", "mode": "main", "command": "new", "chained": true, "trace": "x-main"}}, "广", "H.I.F")
	if run == nil {
		t.Fatal("本战记录要能再打一把")
	}
	run(h)
	if len(h.RunArgs_) != 1 || strings.Contains(strings.Join(h.RunArgs_[0], " "), "chained") {
		t.Fatalf("不带 chained：%v", h.RunArgs_)
	}
}

// 用过「打完选拔接着打本战」：最近一条 hif 是接着开的本战（chained）。再打一把要落到选拔那条上，不单开本战（审查 12-17）。
func TestReplaySkipsChainedMain(t *testing.T) {
	h := plugintest.New(map[string]string{
		"catalog lookup": `{"items":{"i_card-skin-ttmr-3-0012":{"kind":"idols","name":"【Luna say maybe】月村手毬","rarity":"SSR","attr":"Vo"}}}`,
		"catalog sprite": `{"path":""}`,
		"run status": `{"current":null,"recent":[
			{"id":"j9","kind":"hif","state":"done","started_at":1763920000,"params":{"idol":"i_card-skin-ttmr-3-0012","mode":"main","command":"new","chained":true}},
			{"id":"j8","kind":"hif","state":"done","started_at":1763910000,"params":{"idol":"i_card-skin-ttmr-3-0012","mode":"qualify","command":"new","then_main":true}}]}`,
	})
	h.HomeDir = t.TempDir()
	tt := produceDialog(t, h, New())
	pickAndStart(t, tt, "再打一把 H.I.F · 月村手毬", "再打一把")
	got := strings.Join(h.RunArgs_[len(h.RunArgs_)-1], " ")
	if !strings.Contains(got, "--mode qualify") || strings.Contains(got, "chained") {
		t.Errorf("要按选拔那条开：%v", got)
	}
}
