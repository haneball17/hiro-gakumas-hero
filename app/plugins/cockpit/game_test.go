package cockpit

import (
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// N126：一局培育停了再续打会拆成几个任务（run status 给 game / segments / segment）。运行状态页原来一段一段分开看，
// 看不出这几个任务是同一局，成绩也只有点进的那一段。现在同一局有几段时，最上面先给整局成绩和复盘，下面列出每一段和它停下的原因。
func gameHost() *plugintest.Host {
	h := plugintest.New(map[string]string{"run review": `{"path":"/tmp/r.html"}`})
	segs := []string{"g1", "g2", "g3"}
	score := func(n float64) *float64 { return &n }
	add := func(i int, state, reason string, exams ...float64) {
		id := segs[i]
		v := h.Job(id)
		v.Job = &plugin.Job{ID: id, Kind: "hajime", State: state, Summary: "初 · 月村手毬", Reason: reason,
			StartedAt: 1763900000 + float64(i*3600), Game: "g1", Segments: segs, Segment: i + 1}
		v.State, v.Final, v.Loaded = state, true, true
		if len(exams) > 0 {
			var es []plugin.ExamScore
			for _, e := range exams {
				es = append(es, plugin.ExamScore{Label: "hajime-midterm", Score: score(e)})
			}
			v.Events = []plugin.JobEvent{{Seq: 1, Type: "report", Exams: es}}
		}
	}
	add(0, "failed", "游戏画面 3 分钟没有变化，任务已停下。看看游戏停在哪一页，处理好后可以接着打", 1200)
	add(1, "stopped", "", 1200, 2400)
	add(2, "done", "", 1200, 2400, 13928)
	return h
}

func TestGameSegmentsShowWholeGameFirst(t *testing.T) {
	for _, wide := range []bool{true, false} {
		h, p := gameHost(), New()
		draw := func(c *ui.Context) { p.Page(c, h, "job:g2") }
		if !wide {
			draw = func(c *ui.Context) { p.Panel(c, h, "job:g2") }
		}
		tt := ui.NewTester(draw, 1180, 1400)
		tt.Frame()
		head, ok := tt.Find("这一局分了 3 段")
		if !ok {
			t.Fatalf("wide=%v 没写「这一局分了 3 段」：%q", wide, tt.Texts())
		}
		if !tt.HasText("13,928") {
			t.Errorf("wide=%v 整局成绩要用最后一段的（13,928）：%q", wide, tt.Texts())
		}
		if _, ok := tt.Find("成绩"); ok {
			t.Errorf("wide=%v 分段的局不再另给一节只属于这一段的「成绩」", wide)
		}
		for _, want := range []string{"第 1 段", "第 2 段（正在看）", "第 3 段",
			"游戏画面 3 分钟没有变化，任务已停下。看看游戏停在哪一页，处理好后可以接着打", "手动停下", "打完了"} {
			if !tt.HasText(want) {
				t.Errorf("wide=%v 少了「%s」：%q", wide, want, tt.Texts())
			}
		}
		if r, ok := tt.Find("结果"); ok && r.Y < head.Y {
			t.Errorf("wide=%v 整局放在最上面：「结果」在 y=%.0f，「这一局分了 3 段」在 y=%.0f", wide, r.Y, head.Y)
		}
		if err := tt.Click("查看复盘"); err != nil {
			t.Fatalf("wide=%v 整局要有复盘入口：%v", wide, err)
		}
		tt.Frame()
		if got := h.Calls[len(h.Calls)-1]; got[len(got)-1] != "g3" {
			t.Errorf("wide=%v 复盘按最后一段生成（整局）：%v", wide, got)
		}
		if err := tt.Click("第 1 段"); err != nil {
			t.Fatalf("wide=%v 每一段能点进去：%v", wide, err)
		}
		if h.Panel != [2]string{"cockpit", "job:g1"} {
			t.Errorf("wide=%v 点第 1 段应打开它的任务页：%v", wide, h.Panel)
		}
	}
}

func TestSingleSegmentKeepsOwnScores(t *testing.T) {
	h, p := gameHost(), New()
	v := h.Job("g3")
	v.Job.Segments, v.Job.Segment = []string{"g3"}, 1
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "job:g3") }, 1180, 1200)
	tt.Frame()
	if tt.HasText("这一局分了") {
		t.Errorf("只有一段不用写分段：%q", tt.Texts())
	}
	if _, ok := tt.Find("成绩"); !ok {
		t.Errorf("只有一段时照旧给「成绩」：%q", tt.Texts())
	}
}
