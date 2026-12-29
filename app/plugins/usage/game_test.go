package usage

import (
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// N126（c）：一局停了再续打会拆成几个任务。usage job 另给 game（整局合计），usage recent 一局一行（segments）。
// 本局花费卡、明细页先写整局，再写这一段；「最近每局」标出分了几段。
const gameJobJSON = `{"job":"J3","calls":3,"total":9000,"cost":{"CNY":0.12},"subscription_usd":0,"unpriced":0,"no_usage":0,"failed":0,
 "by_source":{},"by_model":[],"items":[],"prices_checked":"2026-11-25",
 "game":{"segments":["J1","J2","J3"],"segment":3,"calls":12,"total":34000,"cost":{"CNY":0.42},"subscription_usd":0,"unpriced":0,"no_usage":0,"failed":0}}`

const gameRecentJSON = `{"jobs":[
 {"job":"20261124-030000-cccc","kind":"hajime","summary":"初 · 篠澤広","calls":12,"total":34000,"cost":{"CNY":0.42},
  "segments":["20261124-010000-aaaa","20261124-020000-bbbb","20261124-030000-cccc"]},
 {"job":"20261123-010000-dddd","kind":"hajime","summary":"初 · 月村手毬","calls":8,"total":20000,"cost":{"CNY":0.30}}],
 "prices_checked":"2026-11-25"}`

func gameUsageHost() *plugintest.Host {
	return plugintest.New(map[string]string{
		"usage job":     gameJobJSON,
		"usage daily":   dailyJSON,
		"usage monthly": monthlyJSON,
		"usage recent":  gameRecentJSON,
	})
}

func TestJobCardShowsWholeGameFirst(t *testing.T) {
	h, p := gameUsageHost(), New()
	p.OnJobEnd(h, "J3", &plugin.JobView{State: "done", Job: &plugin.Job{ID: "J3", Kind: "hajime"}})
	if len(h.Posted) != 1 {
		t.Fatalf("posted %+v", h.Posted)
	}
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Column(c).Fill().Children(func() { p.Cards["usage-job"](c, h, h.Posted[0]) })
	}, 760, 400)
	head, ok := tt.Find("这一局花费（分了 3 段）")
	if !ok {
		t.Fatalf("卡上要写整局：%q", tt.Texts())
	}
	whole, ok1 := tt.Find("12 次 · 3.4 万 token · 约 ¥0.42")
	part, ok2 := tt.Find("其中第 3 段：3 次 · 9,000 token · 约 ¥0.12")
	if !ok1 || !ok2 || !(head.Y < whole.Y && whole.Y < part.Y) {
		t.Errorf("先整局、再这一段：%q", tt.Texts())
	}
}

func TestJobPageShowsWholeGame(t *testing.T) {
	h, p := gameUsageHost(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "job/J3") }), 520, 900)
	for _, s := range []string{"这一局分了 3 段，一共 12 次 · 3.4 万 token · 约 ¥0.42", "下面是第 3 段：3 次 · 9,000 token · 约 ¥0.12"} {
		if !tt.HasText(s) {
			t.Errorf("明细页没有 %q：%q", s, tt.Texts())
		}
	}
}

func TestRecentMarksSegments(t *testing.T) {
	h, p := gameUsageHost(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 520, 1200)
	if !tt.HasText("初 · 篠澤広（分了 3 段）") {
		t.Errorf("最近每局要标出分了几段：%q", tt.Texts())
	}
	if !tt.HasText("初 平均每局 约 ¥0.36（2 局）") { // 一局一行：3 段的局只算 1 局
		t.Errorf("平均每局按局算：%q", tt.Texts())
	}
}
