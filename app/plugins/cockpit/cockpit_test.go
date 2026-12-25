package cockpit

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func step(seq int, page, src, text string) plugin.JobEvent {
	n := seq
	return plugin.JobEvent{Seq: seq, T: 1763900000 + float64(seq*60), Type: "step", Step: &n, Page: page, Source: src, Text: text}
}

func liveHost() *plugintest.Host {
	h := plugintest.New(map[string]string{
		"run pause":  `{"ok":true}`,
		"run stop":   `{"ok":true}`,
		"run status": `{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初 · 月村手毬","started_at":1763900000},"recent":[{"id":"j6","kind":"nia","state":"done","summary":"N.I.A · 篠澤広","started_at":1763800000}]}`,
	})
	h.Live = "j7"
	v := h.Job("j7")
	v.Job = &plugin.Job{ID: "j7", Kind: "hajime", State: "running", Summary: "初 · 月村手毬", StartedAt: 1763900000}
	v.State = "running"
	v.Events = []plugin.JobEvent{
		step(1, "EVENT_CHOICE", "rule", "选第 2 个选项（体力 +）"),
		step(2, "SELECT_DRINK", "deepseek", "画面没认出来，问了一下 LLM"),
		step(3, "ACTION_SELECT", "gnrpa", "声乐课「レッスン」：声乐离上限还差 210"),
	}
	return h
}

func TestRunCardStreamsSteps(t *testing.T) {
	h, p := liveHost(), New()
	_, view := p.Cards["run"], p.Cards["run"]
	tt := ui.NewTester(func(c *ui.Context) { view(c, h, plugin.Card{"type": "run", "jobId": "j7"}) }, 760, 600)
	latest := h.Job("j7").Events[2]
	wantClock := time.Unix(int64(latest.T), 0).Format("15:04:05")
	for _, s := range []string{wantClock, "选行动", "算法", "LLM", "规则", "声乐课「レッスン」：声乐离上限还差 210", "选第 2 个选项（体力 +）"} {
		if !tt.HasText(s) {
			t.Errorf("对局卡里没有 %q：%q", s, tt.Texts())
		}
	}
	if tt.HasText("现在") {
		t.Error("已完成的步骤不应标为现在")
	}
	// 最新一步在最下面（流式往下长）
	r1, _ := tt.Find("选第 2 个选项（体力 +）")
	r3, _ := tt.Find("声乐课「レッスン」：声乐离上限还差 210")
	if r3.Y <= r1.Y {
		t.Error("最新的步骤应在下面")
	}
}

func TestPanelHasFrameControlsButNoSteps(t *testing.T) {
	h, p := liveHost(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 520, 760)
	if tt.HasText("声乐课「レッスン」：声乐离上限还差 210") {
		t.Error("右侧面板不放步骤")
	}
	for _, s := range []string{"初 · 月村手毬", "运行中", "决策 3 次"} {
		if !tt.HasText(s) {
			t.Errorf("面板没有 %q：%q", s, tt.Texts())
		}
	}
	if err := tt.Click("暂停"); err != nil {
		t.Fatal(err)
	}
	if !h.Called("run pause --job j7") {
		t.Errorf("暂停没调命令：%v", h.Calls)
	}
}

func TestContextHasLiveJobAndRecentSteps(t *testing.T) {
	h, p := liveHost(), New()
	out := p.Context(context.Background(), h)
	for _, s := range []string{"正在跑：初 · 月村手毬", "3 步", "声乐课", "最近几局", "N.I.A · 篠澤広"} {
		if !strings.Contains(out, s) {
			t.Errorf("上下文没有 %q：\n%s", s, out)
		}
	}
}

// I5：对局结束后，面板还能看到这局的成绩和复盘。
func TestPanelShowsEndedJobScores(t *testing.T) {
	h, p := liveHost(), New()
	score := 4820.0
	v := h.Job("j7")
	v.State = "done"
	v.Job.State = "done"
	v.Events = append(v.Events, plugin.JobEvent{Seq: 9, Type: "report", Exams: []plugin.ExamScore{{Label: "最终试验", Score: &score}}})
	h.Live = ""
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "job:j7") }), 520, 900)
	for _, s := range []string{"初 · 月村手毬", "4,820", "看复盘"} {
		if !tt.HasText(s) {
			t.Errorf("结束后的面板没有 %q：%q", s, tt.Texts())
		}
	}
}

// 12-03：用了种子还原（或别的隐藏信息）的对局，成绩旁明确标出来、战绩单独统计；没用过就没有这行。
func TestPanelMarksSeedRestoreRun(t *testing.T) {
	for _, tc := range []struct{ note string }{{"用了种子还原，战绩单独统计"}, {""}} {
		h, p := liveHost(), New()
		score := 4820.0
		v := h.Job("j7")
		v.State = "done"
		v.Job.State = "done"
		v.Events = append(v.Events, plugin.JobEvent{Seq: 9, Type: "report", Exams: []plugin.ExamScore{{Label: "最终试验", Score: &score}},
			UsesHidden: tc.note != "", HiddenNote: tc.note})
		h.Live = ""
		tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "job:j7") }), 520, 900)
		if got := tt.HasText("用了种子还原，战绩单独统计"); got != (tc.note != "") {
			t.Errorf("note=%q：标注显示=%v，面板文字 %q", tc.note, got, tt.Texts())
		}
		if !tt.HasText("4,820") {
			t.Errorf("成绩没了：%q", tt.Texts())
		}
	}
}

// 面板窄时竖着排：画面在上，按钮在画面下面。
func TestPanelIsVertical(t *testing.T) {
	h, p := liveHost(), New()
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "") }), 380, 900)
	pause, ok := tt.AccessByRole(ui.RoleButton, "暂停")
	if !ok || pause.Bounds.Y < 380 {
		t.Errorf("暂停按钮应在画面下面：%+v", pause.Bounds)
	}
}

// 11-25 review：出错的对局卡底部写原因（原因原来只在日志事件里，对局卡只画 step）
func TestRunCardShowsFailReason(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.State, v.Job.State, v.Job.Reason = "failed", "failed", "没打开支援卡选择列表"
	view := p.Cards["run"]
	tt := ui.NewTester(func(c *ui.Context) { view(c, h, plugin.Card{"type": "run", "jobId": "j7"}) }, 760, 600)
	tt.Frame()
	if !tt.HasText("没打开支援卡选择列表") {
		t.Errorf("对局卡没有出错原因：%q", tt.Texts())
	}
}

// 11-25 review：没有动作的步骤不进流；一场考试合成一行；理由去掉内部用语
func TestStreamMergesExamAndDropsEmpty(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	ex := func(seq int, action, text string) plugin.JobEvent {
		e := step(seq, "HIF_EXAM", "bench", text)
		e.Action = action
		return e
	}
	sel := step(2, "SELECT_CARD", "rule", "选卡 オトメゴコロ（攻略 hajime.style-review.card_pick.stack、加好印象）（牌组精简 [g8-PRO]）")
	sel.Action = "ActivateEffect"
	v.Events = []plugin.JobEvent{
		step(1, "ALLOWANCE", "", ""),
		sel,
		ex(3, "PlayCard", "ExamGnrpa（画面读数）：目線の基本；终局分预测中位 92"),
		ex(4, "UseDrink", "ExamGnrpa（画面读数）：饮料；终局分预测中位 900"),
		ex(5, "PlayCard", "ExamGnrpa（画面读数）：手拍子+；终局分预测中位 10025"),
		ex(6, "Skip", "ExamGnrpa（画面读数）：跳过；终局分预测中位 10025"),
		step(7, "ACTION_SELECT", "rule", "上课程 Vi"),
	}
	view := p.Cards["run"]
	tt := ui.NewTester(func(c *ui.Context) { view(c, h, plugin.Card{"type": "run", "jobId": "j7"}) }, 760, 800)
	tt.Frame()
	all := strings.Join(tt.Texts(), "\n")
	for _, s := range []string{"选卡 オトメゴコロ（加好印象）（牌组精简）", "出了 2 张牌、1 瓶饮料", "预计终局 10025 分", "上课程 Vi"} {
		if !strings.Contains(all, s) {
			t.Errorf("流里没有 %q：%q", s, tt.Texts())
		}
	}
	for _, s := range []string{"没写理由", "[g8-PRO]", "攻略 hajime", "ExamGnrpa", "目線の基本"} {
		if strings.Contains(all, s) {
			t.Errorf("流里不该有 %q：%q", s, tt.Texts())
		}
	}
	// 点开考试那一行看逐回合
	if err := tt.Click("展开这场考试"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if all := strings.Join(tt.Texts(), "\n"); !strings.Contains(all, "出 目線の基本 · 预计终局 92 分") {
		t.Errorf("展开后没有逐回合：%q", tt.Texts())
	}
}

// 11-29 用户定：不列最近任务 / 后台任务，没任务时只放「上一个任务」一张卡，点「看详情」打开那一个
func TestIdleShowsOnlyLastJobNoList(t *testing.T) {
	h := plugintest.New(map[string]string{
		"run status":  `{"current":null,"recent":[{"id":"j9","kind":"scan-memories","state":"failed","summary":"命令行开的扫描","started_at":1763900000,"reason":"掉线"},{"id":"j5","kind":"hajime","state":"done","summary":"更早的一局","started_at":1763800000}]}`,
		"game screen": `{"path":"","width":0,"height":0}`,
	})
	p := New()
	for _, view := range []func(c *ui.Context){
		func(c *ui.Context) { p.Panel(c, h, "") },
		func(c *ui.Context) { p.Page(c, h, "") },
	} {
		tt := ui.NewTester(view, 1000, 1200)
		tt.Frame()
		tt.Frame()
		all := strings.Join(tt.Texts(), "\n")
		for _, want := range []string{"当前无运行中的任务", "最近一次任务", "命令行开的扫描", "掉线"} {
			if !strings.Contains(all, want) {
				t.Errorf("空闲页没有 %q：%q", want, tt.Texts())
			}
		}
		for _, bad := range []string{"更早的一局", "最近任务", "后台任务"} {
			if strings.Contains(all, bad) {
				t.Errorf("空闲页不该有 %q：%q", bad, tt.Texts())
			}
		}
		if err := tt.Click("查看详情"); err != nil {
			t.Fatal(err)
		}
		if h.Panel != [2]string{"cockpit", "job:j9"} {
			t.Errorf("点了没打开这一个：%v", h.Panel)
		}
	}
}

// CodeRabbit #79：两场考试之间只有空步，也要分成两行
func TestEmptyStepSeparatesExams(t *testing.T) {
	ex := func(seq int) plugin.JobEvent {
		e := step(seq, "HIF_EXAM", "bench", "ExamGnrpa（画面读数）：x；终局分预测中位 1")
		e.Action = "PlayCard"
		return e
	}
	rows := streamRows([]plugin.JobEvent{ex(1), ex(2), step(3, "ALLOWANCE", "", ""), ex(4)})
	if len(rows) != 2 || len(rows[0].exam) != 2 || len(rows[1].exam) != 1 {
		t.Errorf("rows %+v", rows)
	}
}

// 后台任务点进来看详情：出错原因要在面板里（外部任务没有对局卡）
func TestPanelDetailShowsFailReason(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.State, v.Job.State, v.Job.Reason = "failed", "failed", "没打开支援卡选择列表"
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "job:j7") }, 420, 1400)
	tt.Frame()
	if !tt.HasText("没打开支援卡选择列表") {
		t.Errorf("面板详情没有出错原因：%q", tt.Texts())
	}
}

// CodeRabbit #79：刷新最近任务失败时保留上次读到的，写明原因
func TestIdleKeepsLastJobWhenRefreshFails(t *testing.T) {
	h := plugintest.New(map[string]string{
		"run status": `{"current":null,"recent":[{"id":"j9","kind":"scan-memories","state":"done","summary":"命令行开的扫描","started_at":1763900000}]}`,
	})
	p := New()
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 420, 1200)
	tt.Frame()
	tt.Frame()
	h.Resp["run status"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "service_down", Message: "服务没开"}}
	h.At = h.At.Add(time.Minute)
	tt.Frame()
	tt.Frame()
	all := strings.Join(tt.Texts(), "\n")
	if !strings.Contains(all, "命令行开的扫描") || !strings.Contains(all, "刷新失败") {
		t.Errorf("刷新失败后：%q", tt.Texts())
	}
}

// 11-24 实测清单「结束后面板空」（11-26 真窗口复现：对话里开的局刚出错停下，右侧面板只写「现在没有在跑的对局」）：
// 没有在跑的局时，显示刚结束的那一局（名字、状态、出错原因 / 成绩、复盘入口），对话里开的也算。
func TestIdlePanelShowsLastEndedJob(t *testing.T) {
	h := plugintest.New(map[string]string{
		"run status": `{"current":null,"recent":[{"id":"j5","kind":"write-formation","state":"failed","summary":"对照编成方案看 初 的编成","started_at":1763990000,"reason":"等不到support 页签"},{"id":"j4","kind":"hajime","state":"done","summary":"更早的一局","started_at":1763800000}]}`,
	})
	h.Chat = map[string]bool{"j5": true, "j4": true}
	v := h.Job("j5")
	v.State = "failed"
	v.Job = &plugin.Job{ID: "j5", Kind: "write-formation", State: "failed", Summary: "对照编成方案看 初 的编成", Reason: "等不到support 页签"}
	p := New()
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "") }, 420, 1400)
	tt.Frame()
	tt.Frame()
	all := strings.Join(tt.Texts(), "\n")
	for _, s := range []string{"当前无运行中的任务", "最近一次任务", "等不到support 页签"} {
		if !strings.Contains(all, s) {
			t.Errorf("空闲面板没有 %q：%q", s, tt.Texts())
		}
	}
	if strings.Contains(all, "更早的一局") {
		t.Errorf("只放最近一局，更早的对话局不进来：%q", tt.Texts())
	}
}

// N6（11-26 G1）：扫描这类任务不说「游玩中」「0 步」「已打」「正在连游戏、开局…」「等第一张画面」，写做到哪了。
func TestScanJobUsesTaskWording(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.Job = &plugin.Job{ID: "j7", Kind: "scan-memories", State: "running", Summary: "扫描回忆库存（只读，不改编成）", StartedAt: float64(h.Now().Unix() - 120)}
	v.Events = []plugin.JobEvent{
		{Seq: 0, Type: "start", Text: "扫描回忆库存"},
		{Seq: 1, Type: "log", Text: "[2026-11-26 04:51:34,433] [INFO] [hiro.produce.memory_picker] 回忆扫描：第 70 页，已读 204 格"},
	}
	card := ui.NewTester(func(c *ui.Context) { p.Cards["run"](c, h, plugin.Card{"type": "run", "jobId": "j7"}) }, 760, 600)
	card.Frame()
	panel := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "job:j7") }), 380, 900)
	panel.Frame()
	for _, tt := range []*ui.Tester{card, panel} {
		if !tt.HasText("回忆扫描：第 70 页，已读 204 格") || !tt.HasText("进行中") {
			t.Errorf("应写做到哪了、状态「进行中」：%q", tt.Texts())
		}
		for _, bad := range []string{"游玩中", "0 步", "正在连游戏、开局…", "等第一张画面", "步数", "决策", "已打"} {
			for _, s := range tt.Texts() {
				if strings.Contains(s, bad) {
					t.Errorf("扫描任务不该出现 %q：%q", bad, s)
				}
			}
		}
	}
	v.State, v.Job.State = "done", "done"
	v.Events = append(v.Events, plugin.JobEvent{Seq: 2, Type: "done", Text: "完成"})
	card.Frame()
	if card.HasText("还没有步骤") {
		t.Errorf("做完的扫描不该写「还没有步骤」：%q", card.Texts())
	}
}

// #109 review：没日志的暂停 / 等接手的任务不说「正在连游戏…」，按状态说。
func TestScanProgressFollowsState(t *testing.T) {
	for state, want := range map[string]string{"running": "正在连接游戏…", "paused": labels.State("paused"), "takeover": labels.State("takeover")} {
		v := &plugin.JobView{State: state, Job: &plugin.Job{Kind: "scan-idols", State: state, PauseReady: true}}
		if got := progress(v); got != want || got == "" {
			t.Errorf("%s：%q，要 %q", state, got, want)
		}
	}
}

// N8（11-26 G1 第 2 轮）：进度行不带本机路径和内部字段。
func TestProgressHidesPaths(t *testing.T) {
	for in, want := range map[string]string{
		"74 张偶像卡 → /Users/matto/x/jobs/1/out.json（complete=True）":                            "74 张偶像卡",
		"406 份回忆 → C:\\Users\\a\\out.json (complete=True)":                                   "406 份回忆",
		"[2026-11-26 04:51:34,433] [INFO] [hiro.produce.memory_picker] 回忆扫描：第 70 页，已读 204 格": "回忆扫描：第 70 页，已读 204 格",
		"406 份回忆 → C:\\Users\\Jane Doe\\hiro\\out.json（complete=True）":                       "406 份回忆",
		"初星課題：总 36/60，这次做了 3 个":                                                              "初星課題：总 36/60，这次做了 3 个",
		"截图存好了 /tmp/hiro/x.png":                                                              "截图存好了",
		"截图存好了 C:\\Users\\Jane Doe\\hiro\\x.png":                                             "截图存好了",
		"74 张偶像卡 → C:\\Program Files (x86)\\hiro\\out.json（complete=True）":                   "74 张偶像卡",
	} {
		if got := tidyProgress(in); got != want {
			t.Errorf("%q → %q，要 %q", in, got, want)
		}
	}
}

// N9：对局卡标题不带「开局前：…」那句。
func TestRunCardTitleFirstLine(t *testing.T) {
	h, p := liveHost(), New()
	h.Job("j7").Job.Summary = "开一局「初」REGULAR（藤田琴音）\n开局前：先读一遍「初」的编成位"
	tt := ui.NewTester(func(c *ui.Context) { p.Cards["run"](c, h, plugin.Card{"type": "run", "jobId": "j7"}) }, 760, 600)
	tt.Frame()
	for _, s := range tt.Texts() {
		if strings.Contains(s, "开局前") {
			t.Errorf("标题不该带开局前说明：%q", s)
		}
	}
	if !tt.HasText("开一局「初」REGULAR（藤田琴音）") {
		t.Errorf("没有标题：%q", tt.Texts())
	}
}

// 11-29 用户：日常任务跑的时候「现在」一行是一大坨 JSON（run_daily 每项一行 JSON）。要白话；认不出的 JSON 不显示，往前找一条。
func TestProgressSpeaksDailyJSON(t *testing.T) {
	for in, want := range map[string]string{
		`{"task": "activity_funds", "impl": "own", "before": "/Users/a/b.png", "result": "领了活动费（31,188 金币）", "ok": true, "seconds": 22.7, "after": "/Users/a/c.png"}`: "活动费：领了活动费（31,188 金币）",
		`{"task": "contest", "impl": "own", "ok": false, "error": "ResumeBlocked: 回首页：60s 没完成"}`:                                                                      "竞赛：没做成（回首页：60s 没完成）",
		`{"task": "mystery", "result": "做了"}`: "做了",
		`{"task": "shop", "ok": false, "result": "买了おすすめ 2 件", "error": "DangerBlocked: 确认框里有ジュエル"}`: "商店：买了おすすめ 2 件；后面没做完（确认框里有ジュエル）",
		`{"x": 1}`: "",
		`{"task": "shop", "result": {"count": 1}}`: "", // 是 JSON 但字段类型对不上：不露原文（#226 CodeRabbit）
		`{不是 JSON`: "{不是 JSON",
		`["a", 1]`: "", // 合法的 JSON 数组：不露原文
		"[2026-11-29 13:00:58,560] [INFO] [hiro.x] 正在读编成位": "正在读编成位", // 普通日志照常
	} {
		if got := tidyProgress(in); got != want {
			t.Errorf("%q → %q，要 %q", in, got, want)
		}
	}
	v := &plugin.JobView{State: "running", Job: &plugin.Job{Kind: "daily", State: "running"}, Events: []plugin.JobEvent{
		{Type: "log", Text: "日常：开始"},
		{Type: "log", Text: `{"x": 1}`},
	}}
	if got := progress(v); got != "日常：开始" {
		t.Errorf("认不出的 JSON 应跳过、显示上一条：%q", got)
	}
}

// N78（11-29 G1r7）：开局前准备读编成位时，对局卡一直写「正在连接游戏…」，用户以为卡死。要显示最近一条进度日志。
func TestProgressUsesKnownPageNames(t *testing.T) {
	for _, tc := range []struct{ page, text, want string }{
		{"ALLOWANCE", "", "活动支给"},
		{"UNMAPPED_PAGE", "正在领取奖励", "正在领取奖励"},
		{"UNMAPPED_PAGE", "", "正在处理游戏画面"},
	} {
		event := plugin.JobEvent{Type: "progress", Page: tc.page, Text: tc.text}
		if got := activityText(event); got != tc.want {
			t.Errorf("activityText(%+v) = %q，要 %q", event, got, tc.want)
		}
	}
}

func TestRunCardShowsPrestartProgress(t *testing.T) {
	h := plugintest.New(nil)
	h.Jobs["j1"] = &plugin.JobView{State: "running", Job: &plugin.Job{ID: "j1", Kind: "hajime", State: "running"}, Events: []plugin.JobEvent{
		{Type: "log", Text: "[2026-11-29 13:00:58,560] [INFO] [hiro.produce.formation_survey] 编成位：回忆编成 7：4 格有东西"},
	}}
	s := &state{busy: map[string]bool{}, review: map[string]string{}, reviewE: map[string]string{}}
	tt := ui.NewTester(func(c *ui.Context) { s.runCard(c, h, "j1") }, 800, 600)
	if !tt.HasText("编成位：回忆编成 7：4 格有东西") || tt.HasText("正在连接游戏…") {
		t.Errorf("开局前准备要显示进度：%q", tt.Texts())
	}
}

// 用户 12-01 定：「停止」要二次确认。点一下变成「再点一次停止」、不发命令；5 秒内再点才停；过了 5 秒作废，再点只是重新进入待确认。
func TestStopNeedsSecondClick(t *testing.T) {
	h, p := liveHost(), New()
	h.At = time.Date(2026, 12, 1, 10, 0, 0, 0, time.Local)
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	stops := func() int {
		n := 0
		for _, c := range h.Calls {
			if strings.HasPrefix(strings.Join(c, " "), "run stop") {
				n++
			}
		}
		return n
	}
	click := func(name string) {
		t.Helper()
		if err := plugintest.ClickButton(tt, name); err != nil {
			t.Fatalf("%v %q", err, tt.Texts())
		}
		tt.Frame()
	}
	click("停止")
	if stops() != 0 || !tt.HasText("再点一次停止") {
		t.Fatalf("第一下不停：%d %q", stops(), tt.Texts())
	}
	if !tt.HasText("5 秒内再点一次才会停止") { // N194：待确认时写明剩几秒
		t.Fatalf("待确认要有倒计时提示：%q", tt.Texts())
	}
	h.At = h.At.Add(2500 * time.Millisecond)
	tt.Frame()
	if !tt.HasText("3 秒内再点一次才会停止") {
		t.Fatalf("倒计时要跟着走：%q", tt.Texts())
	}
	h.At = h.At.Add(3500 * time.Millisecond) // 过了时间作废（共 6 秒）
	tt.Frame()
	if tt.HasText("再点一次停止") || tt.HasText("秒内再点一次才会停止") {
		t.Fatal("过了 5 秒要复原")
	}
	click("停止")
	if stops() != 0 {
		t.Fatal("过期后再点只是重新待确认")
	}
	h.At = h.At.Add(100 * time.Millisecond) // 双击：第二下太近不算
	click("再点一次停止")
	if stops() != 0 || !tt.HasText("再点一次停止") {
		t.Fatalf("双击不该停：%d", stops())
	}
	h.At = h.At.Add(2 * time.Second)
	click("再点一次停止")
	if stops() != 1 {
		t.Errorf("5 秒内第二下才停：%d", stops())
	}
}

// #279 复核：点了第一下「停止」又去点暂停，就不再等第二下。
func TestStopArmClearedByOtherControl(t *testing.T) {
	h, p := liveHost(), New()
	h.At = time.Date(2026, 12, 1, 10, 0, 0, 0, time.Local)
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	for _, name := range []string{"停止", "暂停"} {
		if err := plugintest.ClickButton(tt, name); err != nil {
			t.Fatalf("%v %q", err, tt.Texts())
		}
		tt.Frame()
	}
	if tt.HasText("再点一次停止") {
		t.Error("点了暂停，停止要复原")
	}
}

// #279 复核：置顶卡（只有图标）也要点两下；待确认时字短，不把任务名挤没。
func TestPinnedStopNeedsSecondClick(t *testing.T) {
	h, p := liveHost(), New()
	h.At = time.Date(2026, 12, 1, 10, 0, 0, 0, time.Local)
	tt := ui.NewTester(func(c *ui.Context) { p.Cards["run-pinned"](c, h, plugin.Card{"type": "run-pinned", "jobId": "j7"}) }, 420, 400)
	tt.Frame()
	stops := func() (n int) {
		for _, c := range h.Calls {
			if strings.HasPrefix(strings.Join(c, " "), "run stop") {
				n++
			}
		}
		return
	}
	// 卡片整张是按钮，里面的图标按钮不进读屏树：按位置点最右边的「停止」（28×28，离右边一个内边距）
	card, _ := tt.AccessByRole(ui.RoleButton, "初 · 月村手毬")
	tt.ClickAt(card.Bounds.X+card.Bounds.W-float32(kit.S4)-14, card.Bounds.Y+card.Bounds.H/2)
	tt.Frame()
	if stops() != 0 || !tt.HasText("确认停止") || h.Panel[0] != "" {
		t.Fatalf("第一下不停、不开面板、写「确认停止」：%d %v %q", stops(), h.Panel, tt.Texts())
	}
	if r, ok := tt.Find("初 · 月村手毬"); !ok || r.W < 40 {
		t.Errorf("任务名被挤没了：%+v %v", r, ok)
	}
	h.At = h.At.Add(time.Second)
	r, _ := tt.Find("确认停止")
	tt.ClickAt(r.X+r.W/2, r.Y+r.H/2)
	if stops() != 1 {
		t.Errorf("第二下才停：%d", stops())
	}
}

// N69：复盘（review:<任务>）是整页网页，占满高度；任务详情照旧可以滚动。
func TestReviewRouteIsFullHeight(t *testing.T) {
	p := New()
	if p.FullHeight == nil || !p.FullHeight("review:j1") {
		t.Error("复盘页要占满高度")
	}
	if p.FullHeight("job:j1") || p.FullHeight("") {
		t.Error("任务详情不占满")
	}
}
