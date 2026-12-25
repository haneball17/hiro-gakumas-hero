package cockpit

import (
	"context"
	"image"
	"image/jpeg"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

const collectSummary = "一键全收集：首页数值 → 偶像卡 → 支援卡 → 编成 → 回忆（12 片全读）（只读，不改编成）"

func TestStagePlan(t *testing.T) {
	name, detail := splitTitle(collectSummary)
	if name != "一键全收集" {
		t.Fatalf("name %q", name)
	}
	st, note := stagePlan(detail)
	var labels []string
	for _, s := range st {
		labels = append(labels, s.label)
	}
	if strings.Join(labels, "|") != "首页数值|偶像卡|支援卡|编成|回忆" || note != "只读，不改编成" || st[4].note != "12 片全读" {
		t.Errorf("stages %+v note %q", st, note)
	}
	// 不是多步任务：说明原样
	if st, note := stagePlan("商店不买；硬币扭蛋不抽"); st != nil || note != "商店不买；硬币扭蛋不抽" {
		t.Errorf("daily %+v %q", st, note)
	}
	if st, _ := stagePlan("A → B"); st != nil {
		t.Error("两步不算")
	}
}

func TestStageAtFollowsLog(t *testing.T) {
	_, detail := splitTitle(collectSummary)
	st, _ := stagePlan(detail)
	v := &plugin.JobView{State: "running", Events: []plugin.JobEvent{
		{Type: "log", Text: "一键全收集：第 1/5 步 首页数值"},
		{Type: "log", Text: "一键全收集：第 3/5 步 支援卡"},
		{Type: "log", Text: "某扫描：第 7/18 步"}, // 名字、总数都对不上的不算
	}}
	if got := stageAt(v, st); got != 2 {
		t.Errorf("stageAt %d", got)
	}
	v.State = "done"
	if got := stageAt(v, st); got != 5 {
		t.Errorf("done stageAt %d", got)
	}
	if got := stageAt(&plugin.JobView{State: "running"}, st); got != -1 {
		t.Errorf("no log %d", got)
	}
}

// 11-29 复审：一键全收集 --only 只做几步时，日志编号还是按完整 5 步打的；按步名对上阶段条
func TestStageAtOnlySomeSteps(t *testing.T) {
	_, detail := splitTitle("一键全收集：支援卡 → 编成 → 回忆（12 片全读）（只读，不改编成）")
	st, note := stagePlan(detail)
	if len(st) != 3 || note != "只读，不改编成" {
		t.Fatalf("%+v %q", st, note)
	}
	v := &plugin.JobView{State: "running", Events: []plugin.JobEvent{
		{Type: "log", Text: "一键全收集：第 3/5 步 支援卡"},
		{Type: "log", Text: "一键全收集：第 4/5 步 编成"},
	}}
	if got := stageAt(v, st); got != 1 {
		t.Errorf("应在「编成」：%d", got)
	}
}

// 11-29 复审：最后一步只带一个括号时，那是整件事的说明（标题下面那行），不并进最后一步
func TestStagePlanSingleTrailingNote(t *testing.T) {
	_, detail := splitTitle("一键全收集：首页数值 → 偶像卡 → 支援卡（只读，不改编成）")
	st, note := stagePlan(detail)
	if len(st) != 3 || note != "只读，不改编成" || st[2].note != "" {
		t.Errorf("%+v %q", st, note)
	}
}

// 11-29 复审：正在打的考试是合成一组的最后一行，页面「每一步」不能把它整组去掉；只有一步时也不画空标题
func TestPageRowsKeepsExamGroup(t *testing.T) {
	ex := func(seq int) plugin.JobEvent {
		e := step(seq, "HIF_EXAM", "gnrpa", "出牌")
		e.Action = "PlayCard"
		return e
	}
	v := &plugin.JobView{State: "running", Events: []plugin.JobEvent{step(1, "EVENT_CHOICE", "rule", "选 2"), ex(2), ex(3)}}
	if rows := pageRows(v, true); len(rows) != 2 || len(rows[1].exam) != 2 {
		t.Errorf("考试组被丢了：%+v", rows)
	}
	v.Events = []plugin.JobEvent{step(1, "EVENT_CHOICE", "rule", "选 2")}
	if rows := pageRows(v, true); len(rows) != 0 {
		t.Errorf("唯一一步就在「现在」里：%+v", rows)
	}
	h, p := liveHost(), New()
	h.Job("j7").Events = v.Events
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	if tt.HasText("每一步") {
		t.Errorf("没有可列的步时不画「每一步」：%q", tt.Texts())
	}
	// 最后一步是被过滤掉的空步（ALLOWANCE）时，前面那一步要留在列表里
	v.Events = []plugin.JobEvent{step(1, "EVENT_CHOICE", "rule", "选 2"), step(2, "ALLOWANCE", "", "")}
	if rows := pageRows(v, true); len(rows) != 1 {
		t.Errorf("最后是空步时不该去掉前一步：%+v", rows)
	}
}

func TestLiveStageWinsOverLateStepAndKeepsFreshFrame(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.Events = []plugin.JobEvent{
		{Seq: 1, T: 1001, At: 1001, Type: "progress", Page: "HIF_EXAM", Text: "读取审查日程"},
		{Seq: 2, T: 1002, FrameT: 1002, Type: "frame", Frame: "live.jpg"},
		{Seq: 3, T: 1003, At: 1000, FrameT: 999, Type: "step", Page: "SELECT_CARD", Text: "选卡结束", Frame: "older.jpg"},
		{Seq: 4, T: 1004, Type: "log", Text: "调试日志"},
	}
	if e := activeUpdate(v); e.Seq != 1 || v.LastFrame() != "live.jpg" {
		t.Fatalf("当前阶段或画面回退：%+v，%s", e, v.LastFrame())
	}
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	if !tt.HasText("考试中 · 读取审查日程") || !tt.HasText("步骤记录") || tt.HasText("最近完成的步骤") {
		t.Fatalf("应同时显示正在做的事和已完成的步骤：%q", tt.Texts())
	}
	v.Events = append(v.Events, plugin.JobEvent{Seq: 5, T: 1005, At: 1005, Type: "step", Page: "HIF_EXAM"})
	tt.Frame()
	if !tt.HasText("最近完成的步骤") || tt.HasText("考试中 · 读取审查日程") {
		t.Fatalf("更新的实际步骤应替换旧阶段：%q", tt.Texts())
	}
}

func TestPausedStatusKeepsLastCompletedStep(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	e := step(4, "CONSULT", "gnrpa", "买「青汁」")
	turn, turns := 9, 13
	e.Turn, e.Turns = &turn, &turns
	v.Events = append(v.Events, e)
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "job:j7") }, 1180, 1000)
	for _, state := range []string{"paused", "takeover", "stopping", "done", "failed"} {
		v.State, v.Job.State = state, state
		tt.Frame()
		for _, want := range []string{"最近完成的步骤", "相谈", "算法", "第 9 / 13 步"} {
			if !tt.HasText(want) {
				t.Errorf("%s 丢了 %q：%q", state, want, tt.Texts())
			}
		}
	}
}

// 11-29 复审：截图失败后旧图不能写「刚截的」；有确认卡在等时「刷新画面」不可点、不把时间清零
func TestShotLabelsAndRefreshBlocked(t *testing.T) {
	h := plugintest.New(map[string]string{"run status": `{"current":null,"recent":[]}`})
	p := New()
	s := &state{busy: map[string]bool{}, review: map[string]string{}, reviewE: map[string]string{}}
	_ = p
	s.shot, s.shotOK, s.shotAt = filepath.Join("..", "..", "kit", "logo.png"), h.Now().Add(-10*time.Second), h.Now().Add(-10*time.Second)
	s.shotErr = "连不上游戏：找不到游戏窗口"
	tt := ui.NewTester(func(c *ui.Context) { s.idleFrame(c, h, 260) }, 400, 700)
	tt.Frame()
	if tt.HasText("刚截的游戏画面") {
		t.Errorf("截图失败了还写「刚截的」：%q", tt.Texts())
	}
	h.Pending_ = true
	before := s.shotAt
	tt.Frame()
	_ = tt.Click("刷新画面")
	tt.Frame()
	if !s.shotAt.Equal(before) || h.Called("game screen") {
		t.Errorf("有确认卡在等时不该截：shotAt %v → %v", before, s.shotAt)
	}
}

func TestProgressPartsSplitsLongNote(t *testing.T) {
	m, n := progressParts("回忆扫描：第 5 页，已读 33 格（第一次要把回忆全读一遍，扫完会自己停）")
	if m != "回忆扫描：第 5 页，已读 33 格" || n != "第一次要把回忆全读一遍，扫完会自己停" {
		t.Errorf("%q %q", m, n)
	}
	if m, n := progressParts("回忆扫描（第 5 页）"); m != "回忆扫描（第 5 页）" || n != "" {
		t.Errorf("短括号不拆：%q %q", m, n)
	}
}

func TestFrameBadge(t *testing.T) {
	h := plugintest.New(nil)
	now := float64(h.Now().Unix())
	v := &plugin.JobView{State: "running"}
	if b, live := frameBadge(h, v, now-2); !live || !strings.HasPrefix(b, "实时画面") {
		t.Errorf("新画面 %q %v", b, live)
	}
	if b, live := frameBadge(h, v, now-90); live || b != "画面 1 分钟没更新" {
		t.Errorf("旧画面 %q %v", b, live)
	}
	v.State = "done"
	if b, _ := frameBadge(h, v, now-90); !strings.HasPrefix(b, "最后一帧") {
		t.Errorf("结束 %q", b)
	}
	if b, _ := frameBadge(h, v, 0); b != "" {
		t.Errorf("没画面 %q", b)
	}
}

// 实时画面轮换着删旧图：最新一张已经没了时用前一张，不闪成空框
func TestLatestFrameSkipsDeletedFiles(t *testing.T) {
	dir := t.TempDir()
	src, err := os.ReadFile(filepath.Join("..", "..", "kit", "logo.png"))
	if err != nil {
		t.Skip("没有 logo.png")
	}
	ok := filepath.Join(dir, "a.png")
	if err := os.WriteFile(ok, src, 0o644); err != nil {
		t.Fatal(err)
	}
	v := &plugin.JobView{Events: []plugin.JobEvent{
		{Type: "frame", T: 10, Frame: ok},
		{Type: "frame", T: 20, Frame: filepath.Join(dir, "gone.png")},
	}}
	if p, at := latestFrame(v); p != ok || at != 10 {
		t.Errorf("%q %v", p, at)
	}
}

// 没任务时截一张游戏画面（game screen）；有任务时不截（设备归任务）
func TestIdleTakesScreenOnlyWithoutJob(t *testing.T) {
	h := plugintest.New(map[string]string{"run status": `{"current":null,"recent":[]}`, "game screen": `{"path":"","width":0,"height":0}`})
	p := New()
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1100, 900)
	tt.Frame()
	tt.Frame()
	if !h.Called("game screen") {
		t.Error("空闲时没截画面")
	}
	if !tt.HasText("没截到画面") {
		t.Errorf("截不到要写原因：%q", tt.Texts())
	}
	lh, lp := liveHost(), New()
	lt := ui.NewTester(func(c *ui.Context) { lp.Page(c, lh, "") }, 1100, 900)
	lt.Frame()
	lt.Frame()
	if lh.Called("game screen") {
		t.Error("有任务时不该截画面")
	}
	// 隔 ShotEvery 才重截
	n := 0
	for _, c := range h.Calls {
		if strings.Join(c, " ") == "game screen" {
			n++
		}
	}
	h.At = h.At.Add(5 * time.Second)
	tt.Frame()
	m := 0
	for _, c := range h.Calls {
		if strings.Join(c, " ") == "game screen" {
			m++
		}
	}
	if m != n {
		t.Errorf("5 秒内重截了：%d → %d", n, m)
	}
}

// 页面上一个任务的标题只出现一次（11-29 截图：每一步那张卡又写了一遍），也不列最近任务；画面在左、信息在右，顶端对齐
func TestPageTitleOnceFrameLeft(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.Job.Summary = collectSummary
	v.Job.Kind = "collect-all"
	v.Events = []plugin.JobEvent{{Seq: 0, Type: "log", T: 1, Text: "一键全收集：第 5/5 步 回忆"}, {Seq: 1, Type: "log", T: 2, Text: "回忆扫描：第 5 页，已读 33 格"}}
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	n := 0
	for _, s := range tt.Texts() {
		if s == "一键全收集" {
			n++
		}
	}
	if n != 1 {
		t.Errorf("标题出现 %d 次：%q", n, tt.Texts())
	}
	for _, bad := range []string{"最近任务", "后台任务", "步骤记录"} {
		if tt.HasText(bad) {
			t.Errorf("不该有 %q", bad)
		}
	}
	frame, ok1 := tt.Find("等待游戏画面…")
	stage, ok2 := tt.Find("回忆")
	if !ok1 || !ok2 {
		t.Fatalf("找不到画面框或阶段条：%q", tt.Texts())
	}
	if frame.X >= stage.X {
		t.Errorf("画面应在左边：画面 %v 阶段 %v", frame, stage)
	}
}

// 11-29 真窗口：日常每项做完打一行 JSON；带「[时间] [INFO] [模块]」前缀时也要翻成白话、不露路径（#221 评审）
func TestPrefixedJSONLogLine(t *testing.T) {
	line := `[2026-11-29 12:47:53,100] [INFO] [hiro.daily] {"task": "activity_funds", "before": "/Users/x/a-before.png", "result": "领了活动费（31,188 金币）", "ok": true}`
	got := tidyProgress(line)
	if !strings.Contains(got, "领了活动费（31,188 金币）") || strings.Contains(got, "/Users/") || strings.Contains(got, "{") {
		t.Errorf("%q", got)
	}
}

// #221 评审第 1 条（N78）：开局前准备（读编成位、写编成）还没有步骤时，状态页显示最近一条进度，不固定写「正在连接游戏…」
func TestPageShowsPrestartProgress(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.Events = []plugin.JobEvent{{Seq: 0, Type: "log", T: 1, Text: "编成位：memory 编成 7：4 格有东西"}}
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	if !tt.HasText("编成位：memory 编成 7：4 格有东西") {
		t.Errorf("准备阶段要写最近一条进度：%q", tt.Texts())
	}
}

// #221 评审第 4 条：打牌类任务结束后也写结束时间
func TestEndedPlayJobShowsEndTime(t *testing.T) {
	h := plugintest.New(nil)
	end := float64(h.Now().Unix())
	v := &plugin.JobView{State: "done", Job: &plugin.Job{Kind: "hajime", State: "done", StartedAt: end - 600, EndedAt: &end}}
	got := map[string]bool{}
	for _, it := range jobTiles(h, v) {
		got[it[0]] = true
	}
	if !got["决策"] || !got["结束"] {
		t.Errorf("要有决策次数和结束：%v", jobTiles(h, v))
	}
}

// nilJobHost 是还没读到任务时 Job 返回 nil 的宿主（CodeRabbit #221：打开运行状态页时任务详情还没加载）
type nilJobHost struct{ *plugintest.Host }

func (nilJobHost) Job(string) *plugin.JobView { return nil }

func TestPageAndPanelSurviveNilJob(t *testing.T) {
	h := nilJobHost{liveHost()}
	p := New()
	for _, view := range []func(c *ui.Context){
		func(c *ui.Context) { p.Page(c, h, "job:j7") },
		func(c *ui.Context) { p.Panel(c, h, "job:j7") },
	} {
		tt := ui.NewTester(view, 1000, 900)
		tt.Frame()
		if !tt.HasText("正在读取任务…") {
			t.Errorf("没数据时要写正在读取：%q", tt.Texts())
		}
	}
}

func TestChatCardsSurviveNilJob(t *testing.T) {
	h := nilJobHost{liveHost()}
	p := New()
	for _, typ := range []string{"run", "run-pinned"} {
		tt := ui.NewTester(func(c *ui.Context) { p.Cards[typ](c, h, plugin.Card{"type": typ, "jobId": "j7"}) }, 760, 400)
		tt.Frame() // 不 panic 就行
	}
	if p.Context(context.Background(), h) == "" {
		t.Error("上下文不该为空")
	}
}

// 11-30 界面美化：运行状态页。在跑时写「第 N / M 步」；几个数写成一行（不截断）；出错时给下一步（去日常页 / 开局页，只切页）。
func TestStatusPolish(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	turn, turns := 9, 13
	e := step(4, "CONSULT", "gnrpa", "买「青汁」")
	e.Turn, e.Turns = &turn, &turns
	v.Events = append(v.Events, e)
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	if !tt.HasText("第 9 / 13 步") {
		t.Errorf("要写日程进度：%q", tt.Texts())
	}
	for _, x := range tt.Texts() {
		if x == "决策" || x == "已用时" { // 原来的格子标题单独成一段字
			t.Errorf("几个数要写成一行：%q", tt.Texts())
		}
	}

	v.State, v.Job.State, v.Job.Kind, v.Job.Reason = "failed", "failed", "daily", "领礼物后 60 秒没回到首页"
	tt.Frame()
	if !tt.HasText("出错原因") || !tt.HasText("领礼物后 60 秒没回到首页") {
		t.Fatalf("出错原因：%q", tt.Texts())
	}
	if err := tt.Click("去日常页重新开始"); err != nil {
		t.Fatal(err)
	}
	if h.Panel != [2]string{"start", "daily"} || len(h.RunArgs_) != 0 {
		t.Errorf("出错的下一步只切页，不发命令：%v %v", h.Panel, h.RunArgs_)
	}
}

// #266 审查：日程进度只在 1 ≤ turn ≤ turns 时写（和首页同一条边界）。
func TestStatusProgressBounds(t *testing.T) {
	n := func(x int) *int { return &x }
	for _, c := range []struct {
		name        string
		turn, turns *int
		want        bool
	}{
		{"正常", n(9), n(13), true},
		{"最后一步", n(13), n(13), true},
		{"没有总数", n(9), nil, false},
		{"超过总数", n(14), n(13), false},
		{"第 0 步", n(0), n(13), false},
		{"总数 0", n(1), n(0), false},
		{"都没有", nil, nil, false},
	} {
		h, p := liveHost(), New()
		v := h.Job("j7")
		e := step(4, "CONSULT", "gnrpa", "买「青汁」")
		e.Turn, e.Turns = c.turn, c.turns
		v.Events = append(v.Events, e)
		tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
		tt.Frame()
		got := false
		for _, x := range tt.Texts() {
			if strings.HasPrefix(x, "第 ") && strings.HasSuffix(x, " 步") {
				got = true
			}
		}
		if got != c.want {
			t.Errorf("%s：写了进度=%v，要 %v：%q", c.name, got, c.want, tt.Texts())
		}
	}
}

// #266 审查：出错后去哪重新做按任务种类分；lost 也画红框写原因；原因里夹着的程序原话去掉。
func TestStatusFailedNextByKind(t *testing.T) {
	for _, c := range []struct {
		kind, state, label string
		panel              [2]string
	}{
		{"daily", "failed", "去日常页重新开始", [2]string{"start", "daily"}},
		{"hajime", "failed", "去开局页重新开始", [2]string{"start", ""}},
		{"hif", "lost", "去开局页重新开始", [2]string{"start", ""}},
		{"story", "lost", "", [2]string{}},       // 开局页没有主线 / 剧情
		{"main-task", "failed", "", [2]string{}}, // 同上
		{"scan-supports", "failed", "去资料库重新扫描", [2]string{"library", "scan"}},
		{"check-settings", "failed", "去资料库重新扫描", [2]string{"library", "scan"}},
		{"collect-all", "failed", "去资料库重新扫描", [2]string{"library", "scan"}},
		{"scan-formations", "failed", "去编成方案页重新做", [2]string{"plan", ""}}, // 编成在编成方案页读写，资料库没有入口
		{"write-formation", "failed", "去编成方案页重新做", [2]string{"plan", ""}},
		{"selftest", "failed", "", [2]string{}},
		{"zzz-unknown", "failed", "", [2]string{}},
	} {
		h, p := liveHost(), New()
		v := h.Job("j7")
		v.State, v.Job.State, v.Job.Kind, v.Job.Reason = c.state, c.state, c.kind, ""
		if c.state == "failed" {
			v.Job.Reason = "礼物出错（ResumeBlocked: 回首页：60s 没完成）"
		}
		tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
		tt.Frame()
		switch c.state {
		case "failed":
			if !tt.HasText("出错原因") || !tt.HasText("礼物出错（回首页：60s 没完成）") || tt.HasText("ResumeBlocked") {
				t.Errorf("%s：出错原因要去掉程序原话：%q", c.kind, tt.Texts())
			}
		case "lost":
			if !tt.HasText("中断原因") || !tt.HasText("初星助手关掉或重启时这个任务还在跑") {
				t.Errorf("%s：lost 也要写原因：%q", c.kind, tt.Texts())
			}
		}
		for _, l := range []string{"去日常页重新开始", "去开局页重新开始", "去资料库重新扫描", "去编成方案页重新做"} {
			if l != c.label && tt.HasText(l) {
				t.Errorf("%s：不该有 %q", c.kind, l)
			}
		}
		if c.label == "" {
			continue
		}
		if err := tt.Click(c.label); err != nil {
			t.Fatalf("%s：%v %q", c.kind, err, tt.Texts())
		}
		if h.Panel != c.panel || len(h.RunArgs_) != 0 {
			t.Errorf("%s：去 %v（要 %v），不发命令 %v", c.kind, h.Panel, c.panel, h.RunArgs_)
		}
	}
}

// #266 审查：窄了按项换行，「结束」和时间不拆到两行。
func TestTileLineKeepsPairs(t *testing.T) {
	items := [][2]string{{"已用时", "12 分钟"}, {"开始", "14:29"}, {"决策", "5 次"}, {"结束", "14:41"}}
	tt := ui.NewTester(func(c *ui.Context) { tileLine(c, items) }, 150, 200)
	for _, x := range tt.Texts() {
		if strings.HasSuffix(x, "·") {
			t.Errorf("「·」不吊在行尾：%q", x)
		}
	}
	one, _ := tt.Find("· 开始 14:29")
	if first, _ := tt.Find("已用时 12 分钟"); one.Y <= first.Y { // 150 宽放不下一行：要换到下一行，不是挤窄
		t.Errorf("窄了要按项换行：%v %v", first, one)
	}
	for _, s := range []string{"已用时 12 分钟", "· 开始 14:29", "· 决策 5 次", "· 结束 14:41"} {
		r, ok := tt.Find(s)
		if !ok {
			t.Fatalf("%q 要是一整段：%q", s, tt.Texts())
		}
		if r.H > one.H+0.5 || r.X+r.W > 150.5 { // 不折成两行，也不挤出右边（要换到下一行）
			t.Errorf("%q 折成了两行或出界：%v", s, r)
		}
	}
}

// 12-03 用户：游戏没连上时截到整张黑图，「最后一帧」一大块黑。黑屏不贴图，画预设图写原因
func TestBlackFrameShowsPlaceholder(t *testing.T) {
	dir := t.TempDir()
	black := filepath.Join(dir, "black.jpg")
	img := image.NewRGBA(image.Rect(0, 0, 72, 128))
	f, err := os.Create(black)
	if err != nil {
		t.Fatal(err)
	}
	if err := jpeg.Encode(f, img, nil); err != nil {
		t.Fatal(err)
	}
	f.Close()
	tt := ui.NewTester(func(c *ui.Context) { frameBox(c, black, 260, "暂无画面", false) }, 400, 600)
	tt.Frame()
	if !tt.HasText(blankFrameText) {
		t.Errorf("黑屏要写原因：%q", tt.Texts())
	}
	tt2 := ui.NewTester(func(c *ui.Context) { frameBox(c, "", 260, "暂无画面", false) }, 400, 600)
	tt2.Frame()
	if !tt2.HasText("暂无画面") || tt2.HasText(blankFrameText) {
		t.Errorf("没有画面照旧写「暂无画面」：%q", tt2.Texts())
	}
}

// 12-07 用户：报错后要能直接人工重试（原来出错卡只给「去 xx 页」，扫描页又可能被锁住）。
// 非培育类出错给「重试」：直接发同一个任务（照样走确认 / 权限）；一键全收集只重做失败的那几步。培育类、中断的不给（免得多用一次培育）
func TestStatusFailedRetryButton(t *testing.T) {
	collectEv := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 3/5 步 支援卡"},
		{Type: "log", Text: "一键全收集：第 3 步（支援卡）运行出错（退出码 2），已入库的照样保留，接着做下一步"},
		{Type: "log", Text: "一键全收集：第 5/5 步 回忆"}, {Type: "log", Text: "一键全收集：完成 4 步，失败 1 步（支援卡）"}}
	for _, c := range []struct {
		kind, state string
		events      []plugin.JobEvent
		want        string // 发出的命令（空 = 不该有「重试」）
	}{
		{"scan-memories", "failed", nil, "run start scan-memories"},
		{"check-settings", "failed", nil, "run start check-settings"},
		{"collect-all", "failed", collectEv, "run start collect-all --only account,supports"}, // 带上首页数值核账号（#424 CodeRabbit）
		{"hajime", "failed", nil, ""},
		{"scan-memories", "lost", nil, ""},
	} {
		h, p := liveHost(), New()
		v := h.Job("j7")
		v.State, v.Job.State, v.Job.Kind, v.Job.Reason = c.state, c.state, c.kind, "通信エラー 点了 10 次リトライ（50s）还在，停机"
		v.Job.Params = map[string]any{}
		v.Events, v.Final = c.events, true
		tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
		tt.Frame()
		if c.want == "" {
			if tt.HasText("重试") {
				t.Errorf("%s/%s：不该有「重试」：%q", c.kind, c.state, tt.Texts())
			}
			continue
		}
		if err := tt.Click("重试"); err != nil {
			t.Fatalf("%s：要有「重试」：%v %q", c.kind, err, tt.Texts())
		}
		if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != c.want {
			t.Errorf("%s：重试要发 %q，实际 %v", c.kind, c.want, h.RunArgs_)
		}
	}
}

// #424 CodeRabbit：一键全收集的事件还没读完（刚打开运行状态页）时不给「重试」——拿不到失败的是哪几步，会把整个全收集重跑一遍
func TestStatusCollectAllRetryWaitsForEvents(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.State, v.Job.State, v.Job.Kind, v.Job.Reason = "failed", "failed", "collect-all", "第 3 步出错"
	v.Job.Params, v.Events, v.Final = map[string]any{}, nil, false
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	if tt.HasText("重试") || !tt.HasText("去资料库重新扫描") {
		t.Errorf("事件没读完：只给切页，不给「重试」：%q", tt.Texts())
	}
}

// #454：回忆按片扫描（12 片 = 流派 × 模式）每片都要重设筛选、从头读，大库存一片一百多张，看着像「扫了一百多张退出又重来」。
// 「当前进度」把进度行拆开：「回忆扫描 · 片名」、「第 N / M 片」+ 进度条、这片读到哪。
func TestStatusSliceProgress(t *testing.T) {
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.Job.Kind = "collect-all"
	v.Events = []plugin.JobEvent{
		{Seq: 0, Type: "log", T: 1, Text: "一键全收集：第 5/5 步 回忆"},
		{Seq: 1, Type: "log", T: 2, Text: "[2026-12-08 10:00:00,000] [INFO] [hiro.produce.memory_picker] 回忆扫描 第 3 / 12 片（ロジック · 初）：第 5 页，这片已读 33 张，已用 2 分钟"},
	}
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "") }, 1180, 1000)
	tt.Frame()
	for _, want := range []string{"回忆扫描 · ロジック · 初", "第 3 / 12 片", "第 5 页，这片已读 33 张，已用 2 分钟"} {
		if !tt.HasText(want) {
			t.Errorf("要有 %q：%q", want, tt.Texts())
		}
	}
	// 不是按片扫描的行照旧整句显示
	v.Events = append(v.Events, plugin.JobEvent{Seq: 2, Type: "log", T: 3, Text: "回忆扫描：第 5 页，已读 33 格，已用 2 分钟"})
	tt.Frame()
	if !tt.HasText("回忆扫描：第 5 页，已读 33 格，已用 2 分钟") {
		t.Errorf("整表扫描照旧：%q", tt.Texts())
	}
	for _, x := range tt.Texts() {
		if x == "第 3 / 12 片" { // 进度条只跟最新一行；下面「进度记录」里的旧行原样留着
			t.Errorf("最新一行不是按片扫描就不画片进度：%q", tt.Texts())
		}
	}
}

func TestStatusHidesPythonTracebackButKeepsFailureSummary(t *testing.T) {
	// Python 3.12 实际输出：截图超时，先转成连接异常，处理时又出错。
	const trace = `Traceback (most recent call last):
  File "scan_supports.py", line 6, in scan
    frame = screenshot()
            ^^^^^^^^^^^^
  File "scan_supports.py", line 2, in screenshot
    raise TimeoutError("adb exec-out timed out")
TimeoutError: adb exec-out timed out

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "scan_supports.py", line 11, in <module>
    result = scan()
             ^^^^^^
  File "scan_supports.py", line 8, in scan
    raise ConnectionError("device is offline") from exc
ConnectionError: device is offline

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "scan_supports.py", line 13, in <module>
    raise RuntimeError("could not read support cards")
RuntimeError: could not read support cards`
	h, p := liveHost(), New()
	v := h.Job("j7")
	v.Job.Kind, v.Job.Summary = "scan-supports", "扫描支援卡"
	const summary = "读取支援卡失败，设备已断开"
	const reason = "和设备的 adb 连接断了，请重连后重试"
	v.Events = []plugin.JobEvent{
		{Seq: 0, T: 1, Type: "log", Text: "正在读取支援卡列表"},
		{Seq: 1, T: 2, Type: "log", Text: "[2026-12-09 08:00:00,000] [ERROR] [hiro.scan] " + summary},
	}
	for _, line := range strings.Split(trace, "\n") {
		if line == "" { // Job._pump 不发空行
			continue
		}
		seq := len(v.Events)
		v.Events = append(v.Events, plugin.JobEvent{Seq: seq, T: float64(seq + 1), Type: "log", Text: line})
		if got := activeUpdate(v); got.Seq != 1 {
			t.Fatalf("堆栈还在输出时不应盖掉当前进度：%q", got.Text)
		}
	}
	if rows := logRows(v, 5); len(rows) != 2 || rows[0].Text != "正在读取支援卡列表" || rows[1].Text != summary {
		t.Fatalf("进度记录应保留两条普通日志：%+v", rows)
	}
	v.State, v.Job.State, v.Job.Reason = "failed", "failed", reason
	tt := ui.NewTester(func(c *ui.Context) { p.Page(c, h, "job:j7") }, 1180, 1000)
	tt.Frame()
	if !tt.HasText("进度记录") || !tt.HasText(summary) || !tt.HasText(reason) {
		t.Fatalf("失败页缺少可读的进度或原因：%q", tt.Texts())
	}
	for _, text := range tt.Texts() {
		for _, fragment := range []string{"Traceback", "scan_supports.py", "^^^^", "exception was the direct cause", "During handling", "could not read support cards"} {
			if strings.Contains(text, fragment) {
				t.Errorf("失败页不该显示 traceback：%q", text)
			}
		}
	}
	v.Events = append(v.Events, plugin.JobEvent{Seq: len(v.Events), T: 100, Type: "log", Text: "正在检查设备连接"})
	if got := activeUpdate(v); got.Text != "正在检查设备连接" {
		t.Fatalf("堆栈后的普通日志应照常显示：%q", got.Text)
	}
}

func TestSliceLine(t *testing.T) {
	for _, c := range []struct {
		in, title, rest string
		n, m            int
		ok              bool
	}{
		{"回忆扫描 第 3 / 12 片（ロジック · 初）：第 5 页，这片已读 33 张，已用 2 分钟", "回忆扫描 · ロジック · 初", "第 5 页，这片已读 33 张，已用 2 分钟", 3, 12, true},
		{"回忆扫描 第 12 / 12 片（共通 · H.I.F）：读了 134 份", "回忆扫描 · 共通 · H.I.F", "读了 134 份", 12, 12, true},
		{"回忆扫描 第 13 / 12 片（共通 · H.I.F）：读了 134 份", "", "", 0, 0, false},
		{"回忆扫描 第 0 / 12 片（共通 · H.I.F）：读了 134 份", "", "", 0, 0, false},
		{"回忆扫描：第 5 页，已读 33 格", "", "", 0, 0, false},
	} {
		title, n, m, rest, ok := sliceLine(c.in)
		if ok != c.ok || title != c.title || n != c.n || m != c.m || rest != c.rest {
			t.Errorf("%q → %q %d %d %q %v", c.in, title, n, m, rest, ok)
		}
	}
}

// 复审 2 #3：一键全收集的结果行括号里也用「；」（跳过 2 项（H.I.F 编成：未解锁；回忆：未解锁）），结果块一项一个勾时不能从括号中间断开。
func TestResultParts(t *testing.T) {
	cases := map[string][]string{
		"一键全收集：完成 3 步，跳过 2 项（H.I.F 编成：未解锁；回忆：未解锁）": {"一键全收集：完成 3 步，跳过 2 项（H.I.F 编成：未解锁；回忆：未解锁）"},
		"商店：买了 2 件；任务：领了 3 个":                      {"商店：买了 2 件", "任务：领了 3 个"},
		"A（x；y）；B「p；q」；C":                          {"A（x；y）", "B「p；q」", "C"},
		"做完了":                                      {"做完了"},
		"不配对）；后面":                                  {"不配对）", "后面"},
	}
	for in, want := range cases {
		if got := resultParts(in); strings.Join(got, "|") != strings.Join(want, "|") {
			t.Errorf("%q → %q，想要 %q", in, got, want)
		}
	}
}
