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
	v.Events = append(v.Events, plugin.JobEvent{Seq: 99, Type: "step", T: 2, Page: "CONSULT", Source: "gnrpa", Text: "买「青汁」", Turn: &turn, Turns: &turns})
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
		v.Events = append(v.Events, plugin.JobEvent{Seq: 99, Type: "step", T: 2, Page: "CONSULT", Source: "gnrpa", Text: "买「青汁」", Turn: c.turn, Turns: c.turns})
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
