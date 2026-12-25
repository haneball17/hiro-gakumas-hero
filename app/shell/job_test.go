package shell

import (
	"context"
	"fmt"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

func TestClampChatPercent(t *testing.T) {
	for _, c := range []struct{ p, w, want float32 }{
		{55, 1048, 55},                   // 默认：面板 45%
		{10, 1048, 400.0 / 1048 * 100},   // 对话至少 400 px
		{20, 2000, 30},                   // 面板最多 70%
		{95, 1048, 100 - 300.0/1048*100}, // 面板最窄 300 px
	} {
		if got := ClampChatPercent(c.p, c.w); got < c.want-0.01 || got > c.want+0.01 {
			t.Errorf("ClampChatPercent(%v, %v) = %v，要 %v", c.p, c.w, got, c.want)
		}
	}
}

func liveCall(state string) *fakeCall {
	return &fakeCall{resp: map[string]hiroapi.Result{
		"run status": ok(`{"current":{"id":"j7","kind":"hajime","state":"` + state + `","summary":"初 · 月村手毬","started_at":1}, "recent":[]}`),
		"run events": ok(`{"state":"` + state + `","events":[{"seq":0,"t":2,"type":"step","text":"选了上课","step":1,"page":"ACTION_SELECT","source":"gnrpa"}]}`),
	}}
}

func TestLiveJobPinnedAndOpensPanel(t *testing.T) {
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "cockpit", Name: "游戏运行现状", Panel: func(c *ui.Context, _ plugin.Host, _ string) { ui.Text(c, "实时画面") }})
	a, run := newTestApp(newMem(), liveCall("running"), nil, reg)
	a.PollJobs()
	run.Drain()
	tt := ui.NewTester(a.View, 1280, 800)
	if !tt.HasText("初 · 月村手毬") {
		t.Fatalf("没有钉住的对局卡：%q", tt.Texts())
	}
	if v := a.Job("j7"); v == nil || len(v.Steps()) != 1 || !v.Live() {
		t.Fatalf("任务数据 %+v", v)
	}
	if err := tt.Click("初 · 月村手毬"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !a.ui.panelOpen || a.ui.panelPlugin != "cockpit" || !tt.HasText("实时画面") {
		t.Errorf("没打开游戏运行现状：%q", tt.Texts())
	}
}

func TestPollingStopsWhenJobEnds(t *testing.T) {
	call := liveCall("done")
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"done","started_at":1}]}`)
	a, run := newTestApp(newMem(), call, nil, nil)
	a.Job("j7") // 对话里的对局卡要看这局
	a.PollJobs()
	run.Drain()
	if v := a.Job("j7"); v == nil || v.State != "done" || len(v.Events) != 1 {
		t.Fatalf("结束的任务也读一次：%+v", v)
	}
	n := len(call.calls)
	a.PollJobs()
	run.Drain()
	for _, c := range call.calls[n:] {
		if c[0] == "run" && c[1] == "events" {
			t.Errorf("结束了还在读事件：%v", c)
		}
	}
	if a.LiveJob() != "" {
		t.Error("没有活着的任务")
	}
}

func TestConfirmStartOpensPanelOnce(t *testing.T) {
	a, run, _, tt := confirmApp(t, 4102444800)
	a.reg.Add(&plugin.Plugin{ID: "cockpit", Name: "游戏运行现状", Panel: func(c *ui.Context, _ plugin.Host, _ string) {}})
	tt.Click("确认开始")
	run.Drain()
	if !a.ui.panelOpen || a.ui.panelPlugin != "cockpit" {
		t.Error("开局后自动打开游戏运行现状")
	}
	a.ClosePanel()
	a.onJobStarted(plugin.Card{"type": "run", "jobId": "j7"})
	if a.ui.panelOpen {
		t.Error("同一局关掉后不再自动打开")
	}
}

// I4：结束了的任务读到一次之后就不再查事件，即使一条事件都没有。
func TestEndedJobWithoutEventsStopsPolling(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{
		"run status": ok(`{"current":null,"recent":[{"id":"j9","kind":"daily","state":"done","started_at":1}]}`),
		"run events": ok(`{"state":"done","events":[]}`),
	}}
	a, run := newTestApp(newMem(), call, nil, nil)
	a.Job("j9")
	a.PollJobs()
	run.Drain()
	n := len(call.calls)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	for _, c := range call.calls[n:] {
		if c[0] == "run" && c[1] == "events" {
			t.Fatalf("结束的任务还在被查：%v", c)
		}
	}
}

// M13：任务停下要用户管时（接手、出错、结束），在对话里冒一条消息，只冒一次。
// ownJob 让这局属于当前对话（对话里有它的对局卡，像在对话里确认开的局）。
func ownJob(a *App, id string) {
	a.add("agent", "", []plugin.Card{{"type": "run", "jobId": id}})
}

func TestJobStateChangePostsOnce(t *testing.T) {
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, nil, nil)
	a.NewThread()
	ownJob(a, "j7")
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"failed","summary":"初 · 月村手毬","started_at":1}]}`)
	call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	n := 0
	for _, m := range a.Current().Messages {
		if strings.Contains(m.Text, "运行出错") {
			n++
		}
	}
	if n != 1 {
		t.Errorf("出错消息 %d 条", n)
	}
}

// I1：算上下文用的是界面线程上拍下的快照，后台读不到之后的修改。
func TestContextHostIsSnapshot(t *testing.T) {
	a, run := newTestApp(newMem(), liveCall("running"), nil, nil)
	a.PollJobs()
	run.Drain()
	h := a.snapshotHost()
	a.jobs["j7"].Events = nil
	a.live = ""
	if h.LiveJob() != "j7" || len(h.Job("j7").Steps()) != 1 {
		t.Error("快照跟着变了")
	}
}

// 面板默认约 380 px 宽（不是窗口的一半）。
func TestDefaultPanelIsNarrow(t *testing.T) {
	for _, w := range []float32{1048, 1500} {
		p := DefaultChatPercent(w)
		panel := w * (100 - p) / 100
		if panel < 320 || panel > 360 {
			t.Errorf("主区 %v 时面板 %v px", w, panel)
		}
	}
	if got := ClampChatPercent(90, 1048); 1048*(100-got)/100 < 299 {
		t.Errorf("面板最窄 300 px，得到 %v%%", got)
	}
}

// 当前对话里已经有这局的对局卡时，不再在顶上钉一张（不重复、不压住对话）。
func TestNoPinnedCardWhenRunCardInThread(t *testing.T) {
	reg := viewReg()
	a, run := newTestApp(newMem(), liveCall("running"), nil, reg)
	a.NewThread()
	a.PollJobs()
	run.Drain()
	tt := ui.NewTester(a.View, 1280, 800)
	if !tt.HasText("初 · 月村手毬") {
		t.Fatal("别的对话里要钉顶")
	}
	a.Post("", plugin.Card{"type": "run", "jobId": "j7"})
	tt.Frame()
	if a.showPinned() {
		t.Error("对话里有这局的对局卡时不钉顶")
	}
}

// CR#12：任务结束那一轮读事件失败了，下一轮还要再读（最后几步、成绩不能丢）。
func TestFinalEventsRetriedAfterFailure(t *testing.T) {
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, nil, nil)
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"done","started_at":1}]}`)
	call.resp["run events"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "x", Message: "暂时读不到"}}
	a.PollJobs()
	run.Drain()
	call.resp["run events"] = ok(`{"state":"done","events":[{"seq":1,"t":3,"type":"report","exams":[{"label":"最终","score":100}]}]}`)
	a.PollJobs()
	run.Drain()
	if len(a.Job("j7").Report()) == 0 {
		t.Error("结束后的成绩没再读到")
	}
}

func TestOnJobEndCalledOnceWhenJobFinishes(t *testing.T) {
	var ended []string
	reg := &plugin.Registry{}
	reg.Add(&plugin.Plugin{ID: "u", Name: "用量", OnJobEnd: func(h plugin.Host, id string, v *plugin.JobView) {
		ended = append(ended, id+"|"+v.State)
		h.Post("", plugin.Card{"type": "usage-job", "jobId": id})
	}})
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, nil, reg)
	jobThread := a.NewThread()
	a.Post("", plugin.Card{"type": "run", "jobId": "j7"})
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":{"id":"j7","kind":"hajime","state":"paused","summary":"初","started_at":1},"recent":[]}`)
	call.resp["run events"] = ok(`{"state":"paused","events":[]}`)
	a.PollJobs()
	run.Drain()
	if len(ended) != 0 {
		t.Fatalf("暂停不算结束：%v", ended)
	}
	other := a.NewThread() // 用户切到别的对话
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"done","summary":"初","started_at":1}]}`)
	call.resp["run events"] = ok(`{"state":"done","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	if len(ended) != 1 || ended[0] != "j7|done" {
		t.Fatalf("结束钩子 %v", ended)
	}
	has := func(th *Thread) bool {
		for _, m := range th.Messages {
			for _, c := range m.Cards {
				if c["type"] == "usage-job" {
					return true
				}
			}
		}
		return false
	}
	if !has(jobThread) || has(other) {
		t.Fatal("用量卡要发到有这局对局卡的对话里")
	}
}

// 11-25 review：出错原因要写进通知；非培育任务完成不说「成绩和复盘」，用户停下的不说「原因在最后几步里」
func TestJobNoticeTexts(t *testing.T) {
	cases := []struct {
		kind, state, status, events, want, not string
	}{
		{"hajime", "failed", `"reason":"没打开支援卡选择列表"`, `[]`, "运行出错：没打开支援卡选择列表", "最后几步"},
		{"hajime", "failed", ``, `[{"seq":1,"t":1,"type":"log","text":"[2026-11-24 01:31:04,918] [ERROR] [hiro.runtime.play] new 开局要编成号"},{"seq":2,"t":2,"type":"failed","text":"任务出错退出（代码 1），看上面的日志"}]`, "运行出错：new 开局要编成号", "最后几步"},
		{"hajime", "stopped", ``, `[]`, "已停止", "原因"},
		{"scan-memories", "done", ``, `[]`, "已完成", "成绩与复盘"},
		{"scan-idols", "done", ``, `[]`, "资料扫描完成，可前往侧栏", ""},
		// 12-09 日志重构：扫描 / 一键全收集也写「结果：」（完成事件带文字），下一步提示照样要有
		{"scan-supports", "done", ``, `[{"seq":1,"t":1,"type":"done","text":"支援卡扫描完成：120 张"}]`, "已完成：支援卡扫描完成：120 张。资料扫描完成，可前往侧栏", ""},
		{"collect-all", "done", ``, `[{"seq":1,"t":1,"type":"done","text":"一键全收集：完成 5 步"}]`, "已完成：一键全收集：完成 5 步。资料扫描完成，可前往侧栏", ""},
		{"write-formation", "done", `"params":{"scenario":"hajime"}`, `[]`, "前往「开局」", ""},
		{"hajime", "done", ``, `[]`, "成绩与复盘", ""},
		// 12-09 日志重构：没用上的功能也写进通知（偶像之路整场退回 uinet，原来对话里一个字都没有）
		{"tower", "done", `"degraded":[{"what":"出牌搜索","fallback":"uinet","count":3,"why":{"不知道这一层的考试设置":3},"where":["tower-6"]}]`, `[]`,
			"另外有 1 项功能没用上：出牌搜索没用上 3 次，改用 uinet：不知道这一层的考试设置（tower-6）。", ""},
		{"tower", "failed", `"reason":"第 11 层 3 次都没过关","degraded":[{"what":"出牌搜索","fallback":"uinet","count":1}]`, `[]`,
			"运行出错：第 11 层 3 次都没过关。另外有 1 项功能没用上：出牌搜索没用上 1 次，改用 uinet。", ""},
	}
	for _, c := range cases {
		call := liveCall("running")
		a, run := newTestApp(newMem(), call, nil, nil)
		a.NewThread()
		ownJob(a, "j7")
		a.PollJobs()
		run.Drain()
		extra := ""
		if c.status != "" {
			extra = "," + c.status
		}
		call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"` + c.kind + `","state":"` + c.state + `","summary":"某任务","started_at":1` + extra + `}]}`)
		call.resp["run events"] = ok(`{"state":"` + c.state + `","events":` + c.events + `}`)
		for i := 0; i < 3; i++ {
			a.PollJobs()
			run.Drain()
		}
		got := ""
		for _, m := range a.Current().Messages {
			if strings.Contains(m.Text, "某任务") {
				got = m.Text
			}
		}
		if !strings.Contains(got, c.want) || (c.not != "" && strings.Contains(got, c.not)) {
			t.Errorf("%s/%s：%q", c.kind, c.state, got)
		}
	}
}

// 11-25 review：命令行等外部发起的任务不进对话（原来 26 条通知全塞进一个「新对话」），只在「后台任务」里看
func TestExternalJobNotPostedToChat(t *testing.T) {
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, nil, nil)
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"failed","summary":"初 · 月村手毬","started_at":1,"reason":"掉线"}]}`)
	call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	if len(a.threads) != 0 {
		t.Fatalf("外部任务不该建对话：%d 个", len(a.threads))
	}
	if a.ChatJob("j7") {
		t.Error("外部任务不该算对话里开的")
	}
}

// 在对话里确认开的局：通知回到那个对话，哪怕用户已经切到别的对话（「agent 发起的对局直接统计进当前会话」）
func TestChatJobNoticeGoesToItsThread(t *testing.T) {
	a, run, call, tt := confirmApp(t, 4102444800)
	first := a.Current()
	if err := tt.Click("确认开始"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	if !a.ChatJob("j7") {
		t.Fatal("确认卡开的局应算这个对话的")
	}
	call.resp["run status"] = ok(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":1},"recent":[]}`)
	call.resp["run events"] = ok(`{"state":"running","events":[]}`)
	a.PollJobs()
	run.Drain()
	a.NewThread()
	other := a.Current()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"done","summary":"初","started_at":1}]}`)
	call.resp["run events"] = ok(`{"state":"done","events":[]}`)
	a.PollJobs()
	run.Drain()
	if len(other.Messages) != 0 {
		t.Errorf("通知跑到了别的对话：%+v", other.Messages)
	}
	last := first.Messages[len(first.Messages)-1]
	if !strings.Contains(last.Text, "已完成") {
		t.Errorf("通知没回到开局的对话：%q", last.Text)
	}
}

func TestOtherPanelKeepsLiveJobStrip(t *testing.T) {
	// 11-25 Windows：面板只有一个位置，开资料库后看不到任务还在不在跑
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "cockpit", Name: "游戏运行现状", Panel: func(c *ui.Context, _ plugin.Host, route string) { ui.Text(c, "现状 "+route) }})
	reg.Add(&plugin.Plugin{ID: "lib2", Name: "资料库2", Panel: func(c *ui.Context, _ plugin.Host, _ string) { ui.Text(c, "资料内容") }})
	a, run := newTestApp(newMem(), liveCall("running"), nil, reg)
	a.PollJobs()
	run.Drain()
	a.OpenPanel("lib2", "")
	tt := ui.NewTester(a.View, 1280, 800)
	if !tt.HasText("资料内容") {
		t.Fatalf("没打开资料库：%q", tt.Texts())
	}
	n := 0
	for _, s := range tt.Texts() {
		if s == "初 · 月村手毬" {
			n++
		}
	}
	if n < 2 { // 对话顶上钉着一张，面板顶上一条
		t.Fatalf("面板顶上没有正在跑的任务：%q", tt.Texts())
	}
	a.onJobStarted(map[string]any{"jobId": "j8"})
	if a.ui.panelPlugin != "cockpit" || a.ui.panelRoute != "job:j8" {
		t.Errorf("开局自动打开的不是这局：%q %q", a.ui.panelPlugin, a.ui.panelRoute)
	}
}

// G1-F2（11-26）：扫描这类任务出错后给「再试一次」，按原参数重新发起；培育类不给（免得误开新一局）。
func TestFailedScanOffersRetry(t *testing.T) {
	fail := func(kind, params string) (*App, *SyncRunner, *fakeCall) {
		call := liveCall("running")
		a, run := newTestApp(newMem(), call, nil, viewReg())
		a.NewThread()
		ownJob(a, "j7")
		a.PollJobs()
		run.Drain()
		call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"` + kind + `","state":"failed","summary":"某任务","started_at":1,"params":` + params + `,"reason":"游戏不在首页"}]}`)
		call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
		for i := 0; i < 3; i++ {
			a.PollJobs()
			run.Drain()
		}
		return a, run, call
	}
	retryOf := func(a *App) plugin.Card {
		for _, m := range a.Current().Messages {
			for _, c := range m.Cards {
				if c["type"] == "retry" {
					return c
				}
			}
		}
		return nil
	}
	if c := retryOf(func() *App { a, _, _ := fail("hajime", `{"idol":"i_card-x"}`); return a }()); c != nil {
		t.Errorf("培育类不该给重试：%v", c)
	}
	a, run, call := fail("check-settings", `{"fix":true,"scenario":null,"dry_run":false}`)
	c := retryOf(a)
	if c == nil {
		t.Fatal("扫描类出错应给「再试一次」")
	}
	tt := ui.NewTester(a.View, 1280, 800)
	tt.Frame()
	n := len(call.calls)
	if err := tt.Click("重试"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	got := ""
	for _, x := range call.calls[n:] {
		if len(x) > 1 && x[0] == "run" && x[1] == "start" {
			got = strings.Join(x, " ")
		}
	}
	if got != "run start check-settings --fix" {
		t.Errorf("重试命令 %q", got)
	}
	tt.Frame()
	if c["used"] != true {
		t.Error("点过以后应记成已重新发起")
	}
}

// #108 review：「再试一次」自己发起失败（CLI 报错）时按钮要留着，玩家还能再点。
func TestRetryKeptWhenResubmitFails(t *testing.T) {
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, nil, viewReg())
	a.NewThread()
	ownJob(a, "j7")
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"scan-idols","state":"failed","summary":"扫描偶像卡","started_at":1,"params":{},"reason":"游戏不在首页"}]}`)
	call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	call.resp["run start scan-idols"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "busy", Message: "有别的任务在跑"}}
	tt := ui.NewTester(a.View, 1280, 800)
	tt.Frame()
	if err := tt.Click("重试"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if _, ok := tt.AccessByRole(ui.RoleButton, "重试"); !ok {
		t.Errorf("重试没发起成，按钮应留着：%q", tt.Texts())
	}
	delete(call.resp, "run start scan-idols")
	if err := tt.Click("重试"); err != nil {
		t.Fatal(err)
	}
	run.Drain()
	tt.Frame()
	if !tt.HasText("已重试：扫描偶像卡") {
		t.Errorf("发起成功后应变成一行字：%q", tt.Texts())
	}
}

// N36（G1 第 3 轮 11-26）：写编成做完后给「用这套编成开局」，点了把话发给对话助手；只看差异的不给。
func TestWriteFormationDoneOffersStart(t *testing.T) {
	var asked []string
	ask := func(_ context.Context, _ []Turn, text, _ string, _ func(string, string)) (Reply, error) {
		asked = append(asked, text)
		return Reply{Text: "好"}, nil
	}
	done := func(params string, withModel bool) *App {
		call := liveCall("running")
		var as Asker
		if withModel {
			as = ask
		}
		a, run := newTestApp(newMem(), call, as, nil)
		a.NewThread()
		ownJob(a, "j7")
		a.PollJobs()
		run.Drain()
		call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"write-formation","state":"done","summary":"把编成方案写进游戏","started_at":1,"params":` + params + `}]}`)
		call.resp["run events"] = ok(`{"state":"done","events":[]}`)
		for i := 0; i < 3; i++ {
			a.PollJobs()
			run.Drain()
		}
		return a
	}
	nextOf := func(a *App) plugin.Card {
		for _, m := range a.Current().Messages {
			for _, c := range m.Cards {
				if c["type"] == "next" {
					return c
				}
			}
		}
		return nil
	}
	if c := nextOf(done(`{"scenario":"hajime","dry_run":true}`, true)); c != nil {
		t.Errorf("只看差异不该给开局按钮：%v", c)
	}
	if c := nextOf(done(`{"scenario":"hajime","dry_run":false}`, false)); c != nil {
		t.Errorf("没配模型不该给按钮（说点侧栏开局）：%v", c)
	}
	a := done(`{"scenario":"hajime","dry_run":false}`, true)
	c := nextOf(a)
	{
		if c == nil || c["say"] != "用刚写好的编成开一局初" {
			t.Fatalf("写完编成应给开局按钮：%v", c)
		}
		tt := ui.NewTester(a.View, 1280, 800)
		tt.Frame()
		if err := tt.Click("用此编成开局"); err != nil {
			t.Fatal(err)
		}
		tt.Frame()
		if c["used"] != true {
			t.Error("点过应记成已用")
		}
		found := false
		for _, m := range a.Current().Messages {
			if m.Role == "user" && m.Text == "用刚写好的编成开一局初" {
				found = true
			}
		}
		if !found {
			t.Error("点了应把话发出去")
		}
	}
}

// N31（G1 第 3 轮 11-26）：扫描做完、后面还有排队的扫描时不提示下一步；最后一项做完才提示。
func TestScanDoneHintOnlyWhenNothingQueued(t *testing.T) {
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, nil, nil)
	a.NewThread()
	ownJob(a, "j7")
	a.add("agent", "", []plugin.Card{{"type": "confirm", "queueJob": "j7", "queue": []any{map[string]any{"id": "p2", "summary": "扫描回忆"}}}})
	if !a.queuedAfter("j7") {
		t.Fatal("合并卡记着 j7 后面还有一项")
	}
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"scan-supports","state":"done","summary":"扫描支援卡","started_at":1}]}`)
	call.resp["run events"] = ok(`{"state":"done","events":[]}`)
	a.PollJobs()
	run.Drain()
	done := false
	for _, m := range a.Current().Messages {
		if strings.Contains(m.Text, "「扫描支援卡」已完成") {
			done = true
		}
		if strings.Contains(m.Text, "资料扫描完成") {
			t.Errorf("后面还有排队的扫描，不该提示：%q", m.Text)
		}
	}
	if !done {
		t.Error("做完的通知应该发了")
	}
}

// N27（G3 第 3 轮 11-26）：扫描都做完、配了模型时给「打一把初」「打一把 N.I.A」按钮，点了把话发出去。
func TestScanDoneOffersStartButtons(t *testing.T) {
	var asked []string
	ask := func(_ context.Context, _ []Turn, text, _ string, _ func(string, string)) (Reply, error) {
		asked = append(asked, text)
		return Reply{Text: "好"}, nil
	}
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, ask, nil)
	a.NewThread()
	ownJob(a, "j7")
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"scan-idols","state":"done","summary":"扫描偶像卡","started_at":1}]}`)
	call.resp["run events"] = ok(`{"state":"done","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	var labels []string
	for _, m := range a.Current().Messages {
		for _, c := range m.Cards {
			if c["type"] == "next" {
				labels = append(labels, c["label"].(string))
			}
		}
	}
	if strings.Join(labels, ",") != "打一把初,打一把 N.I.A" {
		t.Fatalf("扫描做完应给开局按钮：%v", labels)
	}
	tt := ui.NewTester(a.View, 1280, 800)
	tt.Frame()
	if err := tt.Click("打一把初"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	run.Drain()
	found := false
	for _, m := range a.Current().Messages {
		if m.Role == "user" && m.Text == "打一把初" {
			found = true
		}
	}
	if !found {
		t.Error("点了应把「打一把初」发出去")
	}
}

// N59（G1 第 5 轮 11-26）：一键全收集做完也给「打一把初」「打一把 N.I.A」。
func TestCollectAllDoneOffersStartButtons(t *testing.T) {
	ask := func(_ context.Context, _ []Turn, text, _ string, _ func(string, string)) (Reply, error) {
		return Reply{Text: "好"}, nil
	}
	call := liveCall("running")
	a, run := newTestApp(newMem(), call, ask, nil)
	a.NewThread()
	ownJob(a, "j7")
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"collect-all","state":"done","summary":"一键全收集","started_at":1}]}`)
	call.resp["run events"] = ok(`{"state":"done","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	var labels []string
	for _, m := range a.Current().Messages {
		for _, c := range m.Cards {
			if c["type"] == "next" {
				labels = append(labels, c["label"].(string))
			}
		}
	}
	if strings.Join(labels, ",") != "打一把初,打一把 N.I.A" {
		t.Fatalf("一键全收集做完应给开局按钮：%v", labels)
	}
}

// N61（G1 第 5 轮 11-27）：开局任务停在开局前准备（写编成）、游戏还没开局，给「再试一次」；开了局的不给。
func TestPreStartFailureOffersRetry(t *testing.T) {
	retryAfterState := func(params, events, evState string) (plugin.Card, string) { //nolint:unparam
		call := liveCall("running")
		call.resp["run events"] = ok(`{"state":"running","events":[]}`) // 开局前准备阶段还没有对局步骤
		a, run := newTestApp(newMem(), call, nil, viewReg())
		a.NewThread()
		ownJob(a, "j7")
		a.PollJobs()
		run.Drain()
		code := "3"
		if strings.Contains(events, "都满了") {
			code = "4"
		}
		if strings.Contains(events, "锁着") {
			code = "7"
		}
		if strings.Contains(events, "账号换成了") {
			code = "8"
		}
		call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"failed","summary":"开一局初","started_at":1,"params":` + params + `,"exit_code":` + code + `,"reason":"认不出排序方向"}]}`)
		call.resp["run events"] = ok(`{"state":"` + evState + `","events":` + events + `}`)
		for i := 0; i < 3; i++ {
			a.PollJobs()
			run.Drain()
		}
		var text string
		for _, m := range a.Current().Messages {
			text = m.Text
			for _, c := range m.Cards {
				if c["type"] == "retry" {
					return c, text
				}
			}
		}
		return nil, text
	}
	retryAfter := func(params, events string) (plugin.Card, string) { return retryAfterState(params, events, "failed") }
	prep := `{"idol":"i_card-x","prepare":true,"prepare_note":"把编成方案写进回忆编成 13 号"}`
	// 终态那一轮读事件失败、手里只有准备阶段的旧日志（其实后来开了局）：不判断、不给重试（#194 CodeRabbit）
	{
		call := liveCall("running")
		call.resp["run events"] = ok(`{"state":"running","events":[{"seq":1,"type":"log","text":"开局前准备：把编成方案写进游戏"}]}`)
		a, run := newTestApp(newMem(), call, nil, viewReg())
		a.NewThread()
		ownJob(a, "j7")
		a.PollJobs()
		run.Drain()
		call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"failed","summary":"开一局初","started_at":1,"params":` + prep + `,"exit_code":1,"reason":"考试里出错"}]}`)
		call.resp["run events"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "service_down", Message: "读不到"}}
		for i := 0; i < 3; i++ {
			a.PollJobs()
			run.Drain()
		}
		for _, m := range a.Current().Messages {
			for _, c := range m.Cards {
				if c["type"] == "retry" {
					t.Errorf("没读到终态事件时不该给重试：%v", c)
				}
			}
		}
	}
	c, text := retryAfter(prep, `[{"seq":1,"type":"log","text":"写编成没成功，没有开局"}]`)
	if c == nil || !strings.Contains(text, "尚未开局") {
		t.Fatalf("开局前准备出错应给重试：%v %q", c, text)
	}
	if args := strings.Join(toStrings(c["args"]), " "); !strings.Contains(args, "--prepare") || !strings.Contains(args, "hajime") {
		t.Errorf("重试命令 %q", args)
	}
	if c, _ := retryAfter(prep, `[{"seq":1,"type":"log","text":"[x] [INFO] [__main__] 开局前准备做完，开局"}]`); c != nil {
		t.Errorf("已经开局的不该给重试：%v", c)
	}
	if c, _ := retryAfter(prep, `[{"seq":1,"type":"step","text":"レッスン","step":1}]`); c != nil {
		t.Errorf("有对局步骤的不该给重试：%v", c)
	}
	if c, _ := retryAfter(prep, `[{"seq":1,"type":"log","text":"停下：「初」的支援卡编成 1–20 号都满了"}]`); c != nil {
		t.Errorf("编成位都满了（退出码 4）重试也没用，不该给：%v", c)
	}
	if c, text := retryAfter(prep, `[{"seq":1,"type":"log","text":"停下：i_card-x 在这个模式里是锁着的"}]`); c != nil || strings.Contains(text, "尚未开局") {
		t.Errorf("偶像卡锁着（退出码 7）重试会再被拦，不该给重试卡也不该写「游戏尚未开局」：%v %q", c, text)
	}
	if c, text := retryAfter(prep, `[{"seq":1,"type":"log","text":"停下：检测到游戏账号换成了 ZXCV9012（信息库原来是 QWER5678）"}]`); c != nil || strings.Contains(text, "尚未开局") {
		t.Errorf("账号变了（退出码 8）重试会拿旧账号方案开局，不该给重试卡也不该写可点击重试：%v %q", c, text)
	}
	if c, _ := retryAfter(prep, `[]`); c != nil {
		t.Errorf("一条事件都没读到时按开了局算，不该给重试：%v", c)
	}
	if c, _ := retryAfter(`{"idol":"i_card-x"}`, `[]`); c != nil {
		t.Errorf("没有开局前准备的培育不该给重试：%v", c)
	}
}

// N79（G1 第 7 轮 11-29）：开局第 2 步租借支援卡失败（刷新 10 次仍无可用卡或未选中），游戏未进培育未扣体力，给「重试」且保留问号文案。
func TestRentalFailureOffersRetryWithoutPrepareNote(t *testing.T) {
	runCase := func(params, reason, events string, evErr bool) (plugin.Card, string) {
		call := liveCall("running")
		call.resp["run events"] = ok(`{"state":"running","events":[]}`)
		a, run := newTestApp(newMem(), call, nil, viewReg())
		a.NewThread()
		ownJob(a, "j7")
		a.PollJobs()
		run.Drain()
		call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"failed","summary":"开一局初","started_at":1,"params":` + params + `,"exit_code":3,"reason":"` + reason + `"}]}`)
		if evErr {
			call.resp["run events"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "service_down", Message: "读不到"}}
		} else {
			call.resp["run events"] = ok(`{"state":"failed","events":` + events + `}`)
		}
		for i := 0; i < 3; i++ {
			a.PollJobs()
			run.Drain()
		}
		var text string
		for _, m := range a.Current().Messages {
			text = m.Text
			for _, c := range m.Cards {
				if c["type"] == "retry" {
					return c, text
				}
			}
		}
		return nil, text
	}
	why := "刷新租借列表 10 次后仍未找到可用支援卡（目标：Da），未消耗体力已停下。是否先去游戏里关注带目标支援卡的好友后再重试？"
	afterPrep := `[{"seq":1,"type":"log","text":"开局前准备做完，开局"},{"seq":2,"type":"log","text":"支援卡编成核对通过"}]`
	c, text := runCase(`{"idol":"i_card-x","prepare":true}`, why, afterPrep, false)
	if c == nil {
		t.Fatalf("租借阶段停下应给重试：%q", text)
	}
	if strings.Contains(text, "停在开局前写编成") {
		t.Errorf("租借失败不应附加写编成文案：%q", text)
	}
	if strings.HasSuffix(text, "？。") {
		t.Errorf("问号后不应多加句号：%q", text)
	}
	if c2, _ := runCase(`{"idol":"i_card-x"}`, why, `[{"seq":1,"type":"log","text":"支援卡编成核对通过"}]`, false); c2 == nil {
		t.Error("不带 prepare 的开局停在租借阶段也应给重试")
	}
	if c3, _ := runCase(`{"idol":"i_card-x"}`, why, `[{"seq":1,"type":"step","text":"レッスン","step":1}]`, false); c3 != nil {
		t.Errorf("已有对局步骤不该给重试：%v", c3)
	}
	if c4, _ := runCase(`{"idol":"i_card-x"}`, why, afterPrep, true); c4 != nil {
		t.Errorf("未读到终态事件不该给重试：%v", c4)
	}
}

// N41（G2 11-26）：一键全收集第 3 步出错，「再试一次」从第 3 步接着做，不再从首页数值重扫。
func TestCollectAllRetryResumesFromFailedStep(t *testing.T) {
	ev := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 1/5 步 首页数值"}, {Type: "log", Text: "一键全收集：第 2/5 步 偶像卡"},
		{Type: "log", Text: "一键全收集：第 3/5 步 支援卡"}, {Type: "log", Text: "一键全收集：第 3 步（支援卡）出错停下（退出码 1），前面几步已经入库"}}
	got := resumeCollectAll(map[string]any{"only": "account,idols,supports,formations,memories"}, ev)
	// #424 CodeRabbit：原来包含「首页数值」的，重试总把它带上——它核对现在登的是哪个号，换了号不会记到别的账号名下
	if got["only"] != "account,supports,formations,memories" {
		t.Errorf("应从第 3 步接着做（带上首页数值核账号）：%v", got)
	}
	if got := resumeCollectAll(map[string]any{"only": "idols,memories"}, ev); got["only"] != "memories" {
		t.Errorf("原来只做几步时取交集：%v", got)
	}
	if got := resumeCollectAll(map[string]any{}, ev); got["only"] != "account,supports,formations,memories" {
		t.Errorf("没给 only（全做）时也从第 3 步接着：%v", got)
	}
	if got := resumeCollectAll(map[string]any{"only": "account"}, nil); got["only"] != "account" {
		t.Errorf("读不出第几步时原样：%v", got)
	}
}

func toStrings(v any) []string {
	switch x := v.(type) {
	case []string:
		return x
	case []any:
		out := make([]string, 0, len(x))
		for _, s := range x {
			out = append(out, fmt.Sprint(s))
		}
		return out
	}
	return nil
}

// #228 review：连续几张租借卡都和方案不一致（プラン不一致）也算租借格失败，可以重试。
func TestRentalMismatchReasonIsRetryable(t *testing.T) {
	if !isRentalFailureReason("支援卡编成 7 连续 3 张租借卡都和培育方案不一致（プラン不一致），未消耗体力已停下，可重试") {
		t.Error("プラン不一致的停下原因应能重试")
	}
	if isRentalFailureReason("回首页超时") {
		t.Error("别的原因不算租借失败")
	}
}

// 低等级账号设计（按步隔离）：一步失败后后面照样做完，「再试一次」只重做失败的那几步，不能只从最后一步接着做。
func TestCollectAllRetryRedoesOnlyFailedSteps(t *testing.T) {
	ev := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 1/5 步 首页数值"}, {Type: "log", Text: "一键全收集：第 3/5 步 支援卡"},
		{Type: "log", Text: "一键全收集：第 3 步（支援卡）运行出错（退出码 2），已入库的照样保留，接着做下一步"},
		{Type: "log", Text: "一键全收集：第 4/5 步 编成"}, {Type: "log", Text: "一键全收集：第 5/5 步 回忆"},
		{Type: "log", Text: "一键全收集：第 5 步（回忆）运行出错（退出码 3），已入库的照样保留，接着做下一步"}}
	if got := resumeCollectAll(map[string]any{}, ev); got["only"] != "account,supports,memories" {
		t.Errorf("只重做失败的第 3、5 步：%v", got)
	}
	keep := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 2/5 步 偶像卡"}, {Type: "log", Text: "一键全收集：第 2 步（偶像卡）要保留现场，后面的步骤不做了"}}
	if got := resumeCollectAll(map[string]any{}, keep); got["only"] != "account,idols,supports,formations,memories" {
		t.Errorf("保留现场停下的：从那一步起都没做：%v", got)
	}
}

// #371 CodeRabbit：任务中途崩掉（没有最后的汇总）时，不能只重做认出来的失败步，没开始的后面几步也要做。
func TestCollectAllRetryWithoutSummaryKeepsSuffix(t *testing.T) {
	ev := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 2/5 步 偶像卡"},
		{Type: "log", Text: "一键全收集：第 2 步（偶像卡）运行出错（退出码 2），已入库的照样保留，接着做下一步"},
		{Type: "log", Text: "一键全收集：第 3/5 步 支援卡"}}
	if got := resumeCollectAll(map[string]any{}, ev); got["only"] != "account,idols,supports,formations,memories" {
		t.Errorf("没有汇总：失败的第 2 步 + 第 3 步起都要做：%v", got)
	}
}

// 按步隔离后进程被杀 / 崩溃：第 2 步出错、第 4 步只有开始行没有结束，重试要做 2、4、5，不能漏掉没跑完的 4、5。
func TestCollectAllRetryAlsoRedoesStepsLeftUnfinished(t *testing.T) {
	ev := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 1/5 步 首页数值"}, {Type: "log", Text: "一键全收集：第 2/5 步 偶像卡"},
		{Type: "log", Text: "一键全收集：第 2 步（偶像卡）运行出错（退出码 2），已入库的照样保留，接着做下一步"},
		{Type: "log", Text: "一键全收集：第 3/5 步 支援卡"}, {Type: "log", Text: "一键全收集：第 4/5 步 编成"}}
	if got := resumeCollectAll(map[string]any{}, ev); got["only"] != "account,idols,formations,memories" { // 带上首页数值核账号（#424）
		t.Errorf("应重做第 2 步和没跑完的第 4、5 步：%v", got)
	}
	// 跑完了（有汇总行）：最后一个开始行的那步是正常做完的，不多加
	done := append(append([]plugin.JobEvent{}, ev...), plugin.JobEvent{Type: "log", Text: "一键全收集：第 5/5 步 回忆"},
		plugin.JobEvent{Type: "log", Text: "一键全收集：完成 3 步，失败 1 步（偶像卡）"})
	if got := resumeCollectAll(map[string]any{}, done); got["only"] != "account,idols" {
		t.Errorf("已有汇总行：只重做失败的第 2 步：%v", got)
	}
	// 12-09 日志重构后汇总行走 hiro.outcome.result：日志里是「结果：一键全收集：完成 …」（有一步失败时任务按失败结束，没有完成事件）
	now := append(append([]plugin.JobEvent{}, ev...), plugin.JobEvent{Type: "log", Text: "一键全收集：第 5/5 步 回忆"},
		plugin.JobEvent{Type: "log", Text: "结果：一键全收集：完成 3 步，失败 1 步（偶像卡）"},
		plugin.JobEvent{Type: "failed", Text: "偶像卡运行出错"})
	if got := resumeCollectAll(map[string]any{}, now); got["only"] != "account,idols" {
		t.Errorf("新格式的汇总行也要认：只重做失败的第 2 步：%v", got)
	}
	if got := resumeCollectAll(map[string]any{"only": "idols,memories"}, ev); got["only"] != "idols,memories" {
		t.Errorf("原来只做几步时取交集：%v", got)
	}
}

// N289：回忆读到一半设备掉线（adb 超时重试后仍超时），一键全收集记「中断」不记「失败」；重试照样要把回忆这步带上（接着读）。
// 偶像卡同时失败：有汇总行时只重做出错的几步——「中断」不认的话回忆会被漏掉。
func TestCollectAllRetryRedoesInterruptedMemories(t *testing.T) {
	ev := []plugin.JobEvent{{Type: "log", Text: "一键全收集：第 1/5 步 首页数值"}, {Type: "log", Text: "一键全收集：第 2/5 步 偶像卡"},
		{Type: "log", Text: "一键全收集：第 2 步（偶像卡）运行出错（退出码 3），已入库的照样保留，接着做下一步"},
		{Type: "log", Text: "一键全收集：第 5/5 步 回忆"},
		{Type: "log", Text: "一键全收集：第 5 步（回忆）中断（退出码 1）：已读 293 份，3 片读完，下次接着读，接着做下一步"},
		{Type: "log", Text: "一键全收集：完成 3 步，中断 1 步（回忆：已读 293 份，3 片读完，下次接着读），失败 1 步（偶像卡）"}}
	if got := resumeCollectAll(map[string]any{}, ev); got["only"] != "account,idols,memories" {
		t.Errorf("失败的偶像卡和中断的回忆都要重做（带首页数值核账号）：%v", got)
	}
}
