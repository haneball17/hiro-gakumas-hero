package shell

import (
	"fmt"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// homeFx 是首页测试的假环境：一个插件报准备状态、给两个入口，run status 由 status 给。
type homeFx struct {
	gameOK bool
	busy   bool   // 正在检测游戏连接
	events string // 覆盖 run events
	status string
	fixed  []string // 被点的入口 / 下一步
	probed int
	only1  bool // 插件只给「开始培育」一个入口
	stock  bool // 另有一个先注册的插件报「库存」（Last，同资料库，N70）
}

func (f *homeFx) app(t *testing.T) (*App, *SyncRunner, *fakeCall, *ui.Tester) {
	t.Helper()
	reg := viewReg()
	reg.Add(&plugin.Plugin{ID: "cockpit", Name: "运行状态", Panel: func(c *ui.Context, _ plugin.Host, route string) { ui.Text(c, "运行状态页"+route) }})
	if f.stock {
		reg.Add(&plugin.Plugin{ID: "lib-fx", Checks: func(plugin.Host) []plugin.Check {
			return []plugin.Check{{Name: "库存", Value: "偶像卡还没扫过", Option: true, Last: true, Fix: "去扫描",
				Run: func(plugin.Host) { f.fixed = append(f.fixed, "去扫描") }}}
		}})
	}
	reg.Add(&plugin.Plugin{ID: "home-fx",
		Checks: func(plugin.Host) []plugin.Check {
			g := plugin.Check{Name: "游戏", Value: "学マス（PlayCover）已连接", OK: true}
			if !f.gameOK {
				g = plugin.Check{Name: "游戏", Value: "没连上游戏", Fix: "检测连接", Busy: f.busy, Run: func(plugin.Host) { f.probed++ }}
			}
			return []plugin.Check{g, {Name: "AI 模型", Value: "DeepSeek", OK: true, Option: true}}
		},
		Starters: func(plugin.Host) []plugin.Starter {
			ss := []plugin.Starter{
				{Label: "开始培育", Sub: "上次：初 · 藤田ことね", Run: func(plugin.Host) { f.fixed = append(f.fixed, "开始培育") }},
				{Label: "领日常奖励", Sub: "已选 6 项", Run: func(plugin.Host) { f.fixed = append(f.fixed, "领日常奖励") }},
			}
			if f.only1 {
				ss = ss[:1]
			}
			return ss
		}})
	status := f.status
	if status == "" {
		status = `{"current":null,"recent":[]}`
	}
	events := f.events
	if events == "" {
		events = `{"state":"running","events":[{"seq":0,"t":1795999000,"type":"step","step":3,"page":"CONSULT","source":"gnrpa","text":"买「青汁」"}]}`
	}
	call := &fakeCall{resp: map[string]hiroapi.Result{"run status": ok(status), "run events": ok(events)}}
	run := &SyncRunner{}
	a := New(Deps{Call: call.Call, Threads: newMem(), Run: run, Home: "/tmp/hiro-test", Now: func() time.Time { return fixedNow },
		OpenIn: func() string { return "" }}, reg)
	tt := ui.NewTester(a.View, 1280, 800)
	a.PollJobs()
	run.Drain()
	tt.Frame()
	return a, run, call, tt
}

func at(d time.Duration) int64 { return fixedNow.Add(-d).Unix() }

// 11-30 界面美化：首页第一次用（游戏没连上）写「先连上游戏」，主按钮是检测连接；入口照样能点开（弹窗里也写原因）。
func TestHomeSetupGivesNextStep(t *testing.T) {
	f := &homeFx{}
	a, _, call, tt := f.app(t)
	if !tt.HasText("先连上游戏") || !tt.HasText("没连上游戏") {
		t.Fatalf("第一次用：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "检测连接"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.probed != 1 {
		t.Errorf("点检测连接要调插件的下一步：%d", f.probed)
	}
	if err := plugintest.ClickButton(tt, "开始培育"); err != nil {
		t.Fatal(err)
	}
	if len(f.fixed) != 1 || f.fixed[0] != "开始培育" {
		t.Errorf("入口照样能点：%v", f.fixed)
	}
	if call.called("run start") || a.Mode() != ModePages {
		t.Errorf("首页不能自己发命令：%v", call.calls)
	}
}

// 空闲：准备状态一行写清（游戏已连接），两个入口；点开始培育走插件的入口（先弹窗，不直接发命令）。
func TestHomeIdle(t *testing.T) {
	f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j5","kind":"hajime","state":"done","summary":"初 · 藤田ことね","started_at":%d,"ended_at":%d}]}`, at(3*time.Hour), at(2*time.Hour))}
	_, _, call, tt := f.app(t)
	for _, s := range []string{"学マス（PlayCover）已连接", "上次：初 · 藤田ことね", "最近", "初 · 藤田ことね", "昨天 23:30"} {
		if !tt.HasText(s) {
			t.Errorf("空闲首页没有 %q：%q", s, tt.Texts())
		}
	}
	if n := countText(tt, "开始"); n != 1 { // 空闲时开始培育那张卡就是主操作，只这一个
		t.Errorf("空闲时要有且只有一个主操作「开始」：%d", n)
	}
	if err := plugintest.ClickButton(tt, "开始培育"); err != nil {
		t.Fatal(err)
	}
	if len(f.fixed) != 1 || call.called("run start") {
		t.Errorf("开始培育走入口：%v %v", f.fixed, call.calls)
	}
}

// 有任务在跑：主卡写这局、最近一步和谁定的，「查看运行状态」去运行状态页；两个入口写为什么现在开始不了。
func TestHomeRunning(t *testing.T) {
	f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初 · 月村手毬","started_at":%d},"recent":[]}`, at(12*time.Minute))}
	a, run, _, tt := f.app(t)
	a.PollJobs()
	run.Drain()
	tt.Frame()
	for _, s := range []string{"运行中", "初 · 月村手毬", "最近完成：相谈", "算法", "买「青汁」", "已用时 12 分钟", "任务进行中，跑完再开始"} {
		if !tt.HasText(s) {
			t.Errorf("在跑没有 %q：%q", s, tt.Texts())
		}
	}
	if tt.HasText("藤田ことね") {
		t.Error("在跑时不写上一局的偶像")
	}
	if tt.HasText("任务运行中 · 查看") {
		t.Error("首页自己画在跑的那局，顶上的进度条不再画第二遍")
	}
	if err := plugintest.ClickButton(tt, "查看运行状态"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if a.ui.pagePlugin != "cockpit" || a.ui.pageRoute != "job:j7" {
		t.Errorf("去运行状态页：%s %s", a.ui.pagePlugin, a.ui.pageRoute)
	}
}

// 上一局出错：写原因和下一步；「知道了」之后不再提醒；超过一天的不提醒。
func TestHomeFailed(t *testing.T) {
	st := fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"daily","state":"failed","summary":"领日常奖励","started_at":%d,"ended_at":%d,"reason":"领礼物后 60 秒没回到首页"}]}`, at(time.Hour), at(50*time.Minute))
	f := &homeFx{gameOK: true, status: st}
	a, _, _, tt := f.app(t)
	for _, s := range []string{"领日常奖励没做完", "领礼物后 60 秒没回到首页", "重新领日常奖励", "查看出错经过"} {
		if !tt.HasText(s) {
			t.Errorf("出错没有 %q：%q", s, tt.Texts())
		}
	}
	if err := plugintest.ClickButton(tt, "重新领日常奖励"); err != nil {
		t.Fatal(err)
	}
	if len(f.fixed) != 1 || f.fixed[0] != "领日常奖励" {
		t.Errorf("重新领走日常弹窗：%v", f.fixed)
	}
	if err := plugintest.ClickButton(tt, "知道了"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if tt.HasText("领日常奖励没做完") || tt.HasText("查看出错经过") {
		t.Errorf("知道了之后不再提醒：%q", tt.Texts())
	}
	_ = a
	old := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"daily","state":"failed","started_at":%d,"ended_at":%d}]}`, at(30*time.Hour), at(29*time.Hour))}
	_, _, _, tt2 := old.app(t)
	if tt2.HasText("没做完") {
		t.Error("超过一天的不在首页提醒")
	}
}

// 对话里有确认卡在等：首页写「有 1 件事等你确认」，「去确认」切到那个对话。
func TestHomePendingGoesToChat(t *testing.T) {
	f := &homeFx{gameOK: true}
	a, _, _, tt := f.app(t)
	th := a.NewThread()
	th.Title = "帮我用手毬打一把初"
	th.Messages = append(th.Messages, &Message{ID: "m1", Role: "agent", Cards: []plugin.Card{ConfirmCard(hiroapi.Pending{ID: "p1", Command: "run start", Summary: "开一局初", ExpiresAt: 4102444800})}})
	a.SetMode(ModePages)
	tt.Frame()
	for _, s := range []string{"有 1 件事等你确认", "AI 助手准备做：开一局初", "在 AI 助手对话「帮我用手毬打一把初」里"} {
		if !tt.HasText(s) {
			t.Errorf("待确认没有 %q：%q", s, tt.Texts())
		}
	}
	if err := plugintest.ClickButton(tt, "去确认"); err != nil {
		t.Fatal(err)
	}
	if a.Mode() != ModeChat || a.Current() != th {
		t.Errorf("去确认切到那个对话：%s", a.Mode())
	}
}

// 四种状态都画得出来，入口都在。
func TestHomeAllStates(t *testing.T) {
	for _, f := range []*homeFx{
		{},
		{gameOK: true},
		{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[]}`, at(time.Minute))},
		{gameOK: true, status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"hif","state":"failed","started_at":%d,"ended_at":%d}]}`, at(time.Hour), at(time.Hour))},
	} {
		_, _, _, tt := f.app(t)
		if !tt.HasText("开始培育") || !tt.HasText("领日常奖励") {
			t.Errorf("没画入口：%q", tt.Texts())
		}
	}
}

func countText(tt *ui.Tester, s string) int {
	n := 0
	for _, x := range tt.Texts() {
		if x == s {
			n++
		}
	}
	return n
}

// CLI 给了日程进度（#263 的 turn / turns）：只在 1 ≤ turn ≤ turns 时写「第 N / M 步」，否则退回「最近完成：页面」（#262 审查）。
func TestHomeRunningProgress(t *testing.T) {
	st := fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初 · 月村手毬","started_at":%d},"recent":[]}`, at(12*time.Minute))
	ev := func(turn string) string {
		return `{"state":"running","events":[{"seq":0,"t":1795999000,"type":"step","step":30,` + turn + `"page":"CONSULT","source":"gnrpa","text":"买「青汁」"}]}`
	}
	for _, c := range []struct{ turn, want, not string }{
		{`"turn":9,"turns":13,`, "第 9 / 13 步 · 相谈", ""},
		{`"turn":9,`, "最近完成：相谈", "第 9"},
		{`"turn":14,"turns":13,`, "最近完成：相谈", "第 14"},
		{`"turn":0,"turns":13,`, "最近完成：相谈", "第 0"},
		{``, "最近完成：相谈", "第"},
	} {
		f := &homeFx{gameOK: true, status: st, events: ev(c.turn)}
		a, run, _, tt := f.app(t)
		a.PollJobs()
		run.Drain()
		tt.Frame()
		if !tt.HasText(c.want) || (c.not != "" && tt.HasText(c.not)) {
			t.Errorf("%s：要有 %q、不要 %q：%q", c.turn, c.want, c.not, tt.Texts())
		}
	}
}

// 首页状态的优先级（#262 审查）：在跑 > 对话待确认 > 上一局出错 > 第一次用 > 空闲；自动开始了的确认卡不算待确认；lost 算出错。
func TestHomeStatePriority(t *testing.T) {
	running := fmt.Sprintf(`{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d}`, at(time.Minute))
	failed := func(state string) string {
		return fmt.Sprintf(`{"id":"j6","kind":"daily","state":"%s","started_at":%d,"ended_at":%d}`, state, at(time.Hour), at(time.Hour))
	}
	cases := []struct {
		name    string
		f       *homeFx
		pending string // "" / "wait" / "auto"
		want    string
	}{
		{"在跑压过出错和待确认", &homeFx{gameOK: true, status: `{"current":` + running + `,"recent":[` + failed("failed") + `]}`}, "wait", HomeRunning},
		{"待确认压过出错", &homeFx{gameOK: true, status: `{"current":null,"recent":[` + failed("failed") + `]}`}, "wait", HomePending},
		{"自动开始的确认卡不算", &homeFx{gameOK: true, status: `{"current":null,"recent":[` + failed("failed") + `]}`}, "auto", HomeFailed},
		{"lost 算出错", &homeFx{gameOK: true, status: `{"current":null,"recent":[` + failed("lost") + `]}`}, "", HomeFailed},
		{"出错压过第一次用", &homeFx{status: `{"current":null,"recent":[` + failed("failed") + `]}`}, "", HomeFailed},
		{"没连游戏是第一次用", &homeFx{}, "", HomeSetup},
		{"空闲", &homeFx{gameOK: true}, "", HomeIdle},
	}
	for _, c := range cases {
		a, run, _, _ := c.f.app(t)
		if c.pending != "" {
			th := a.NewThread()
			card := ConfirmCard(hiroapi.Pending{ID: "p1", Command: "run start", Summary: "开一局初", ExpiresAt: 4102444800})
			if c.pending == "auto" {
				card["auto"] = "read"
			}
			th.Messages = append(th.Messages, &Message{ID: "m1", Role: "agent", Cards: []plugin.Card{card}})
			a.SetMode(ModePages)
		}
		a.PollJobs()
		run.Drain()
		if got := a.homeModel().State; got != c.want {
			t.Errorf("%s：%s，要 %s", c.name, got, c.want)
		}
	}
}

// run status 读失败时首页保持在跑（#262 审查：原来清空 a.live，闪回空闲、亮出「开始」），最近也留着上次的。
func TestHomeKeepsLiveWhenStatusFails(t *testing.T) {
	f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[{"id":"j5","kind":"hajime","state":"done","summary":"初 · 藤田ことね","started_at":%d}]}`, at(time.Minute), at(3*time.Hour))}
	a, run, call, tt := f.app(t)
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "timeout", Message: "读超时"}}
	a.PollJobs()
	run.Drain()
	tt.Frame()
	if a.LiveJob() != "j7" || a.homeModel().State != HomeRunning || len(a.homeModel().Recent) != 1 {
		t.Errorf("读失败要保持在跑、留着最近：live=%q state=%s", a.LiveJob(), a.homeModel().State)
	}
}

// 在跑卡的状态照实写：暂停时写「已暂停」，不写死运行中（#262 审查 / CodeRabbit）。
func TestHomeLivePillFollowsState(t *testing.T) {
	f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"paused","pause_ready":true,"summary":"初","started_at":%d},"recent":[]}`, at(time.Minute)),
		events: `{"state":"paused","events":[{"seq":1,"t":2,"type":"step","page":"CONSULT","turn":9,"turns":13}]}`}
	a, run, _, tt := f.app(t)
	a.PollJobs()
	run.Drain()
	tt.Frame()
	if a.homeModel().Live == nil || a.homeModel().Live.State != "paused" {
		t.Fatalf("要读到暂停：%+v", a.homeModel().Live)
	}
	if !tt.HasText(labels.StateOf("hajime", "paused")) || !tt.HasText("第 9 / 13 步 · 相谈") || a.homeModel().Live.Progress != 9.0/13 {
		t.Errorf("暂停时首页保留日程和状态：%q", tt.Texts())
	}
	a.SetMode(ModeChat)
	tt.Frame()
	if !tt.HasText(labels.State("paused")+" · 第 9 / 13 步 · 相谈") || tt.HasText("运行中 · 已暂停") {
		t.Errorf("对话顶栏使用实际状态：%q", tt.Texts())
	}
}

// 正在检测游戏连接：主按钮灰掉写「检测中…」，点了不再触发检测。
func TestHomeSetupProbing(t *testing.T) {
	f := &homeFx{busy: true}
	_, _, _, tt := f.app(t)
	if !tt.HasText("检测中…") {
		t.Fatalf("检测中要写出来：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "检测中…")
	if f.probed != 0 {
		t.Errorf("检测中不能再点：%d", f.probed)
	}
}

// 11-30 改后 critique 第 3、4 轮：标题写这个状态独有的信息；「任务」只在空闲时写；没连上的那项标「未连接」，老用户掉线不像新手引导。
func TestHomeTitleAndTaskByState(t *testing.T) {
	done := fmt.Sprintf(`{"current":null,"recent":[{"id":"j5","kind":"hajime","state":"done","summary":"初","started_at":%d,"ended_at":%d}]}`, at(3*time.Hour), at(2*time.Hour))
	cases := []struct {
		name string
		f    *homeFx
		want []string
		not  []string
	}{
		{"第一次用", &homeFx{}, []string{"先把游戏连上", "开始前还差这几步", "未连接"}, []string{"没有任务在跑"}},
		{"老用户掉线", &homeFx{status: done}, []string{"游戏没连上", "未连接"}, []string{"开始前还差这几步"}},
		{"空闲", &homeFx{gameOK: true, status: done}, []string{"制作人，今天也来培育吧", "没有任务在跑"}, nil},
		{"在跑", &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[]}`, at(12*time.Minute))},
			[]string{"正在跑：初", "已用时 12 分钟"}, []string{"没有任务在跑"}},
		{"出错", &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"daily","state":"failed","started_at":%d,"ended_at":%d}]}`, at(time.Hour), at(time.Hour))},
			[]string{"日常没做完", "出错原因", "重新领日常奖励"}, []string{"没有任务在跑"}},
	}
	for _, c := range cases {
		a, run, _, tt := c.f.app(t)
		a.PollJobs()
		run.Drain()
		tt.Frame()
		for _, s := range c.want {
			if !tt.HasText(s) {
				t.Errorf("%s：没有 %q：%q", c.name, s, tt.Texts())
			}
		}
		for _, s := range c.not {
			if tt.HasText(s) {
				t.Errorf("%s：不该有 %q", c.name, s)
			}
		}
	}
}

// 「最近」整行能点：进这一局的运行状态（看详情、成绩、复盘）。
func TestHomeRecentOpensJob(t *testing.T) {
	f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j5","kind":"hajime","state":"done","summary":"初 · 藤田ことね","started_at":%d,"ended_at":%d}]}`, at(3*time.Hour), at(2*time.Hour))}
	a, _, _, tt := f.app(t)
	if err := plugintest.ClickButton(tt, "初 · 藤田ことね"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if a.ui.pagePlugin != "cockpit" || a.ui.pageRoute != "job:j5" {
		t.Errorf("点最近那一局：%s %s", a.ui.pagePlugin, a.ui.pageRoute)
	}
}

// #262 审查剩的几处（改回去原来全绿）：最新的一步压过更新的日志、任务名取摘要第一行、主线 / 剧情出错也给「开始培育」、没有的入口不画空卡。
func TestHomeDataDetails(t *testing.T) {
	t.Run("step 优先于 log", func(t *testing.T) {
		f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[]}`, at(time.Minute)),
			events: `{"state":"running","events":[{"seq":0,"t":1795999000,"type":"step","step":3,"page":"CONSULT","source":"gnrpa","text":"买「青汁」"},{"seq":1,"t":1795999001,"type":"log","text":"截图完成"}]}`}
		a, run, _, _ := f.app(t)
		a.PollJobs()
		run.Drain()
		l := a.homeModel().Live
		if l == nil || l.Phase != "最近完成：相谈" || l.Detail != "买「青汁」" {
			t.Errorf("更新的日志不能占住这一步：%+v", l)
		}
		v := a.Job("j7")
		v.Events = append(v.Events, plugin.JobEvent{Type: "progress", Page: "HIF_EXAM", Text: "读取审查日程", At: 1795999002},
			plugin.JobEvent{Type: "step", Page: "CONSULT", T: 1795999003, At: 1795999001})
		if l = a.homeModel().Live; l == nil || l.Phase != "考试中" || l.Detail != "读取审查日程" {
			t.Errorf("晚到的相谈步骤不能覆盖现在的考试进度：%+v", l)
		}
		for i, tc := range []struct{ page, text, phase string }{
			{"ALLOWANCE", "", "活动支给"},
			{"UNMAPPED_PAGE", "正在领取奖励", "正在领取奖励"},
			{"UNMAPPED_PAGE", "", "正在处理游戏画面"},
		} {
			v.Events = append(v.Events, plugin.JobEvent{Type: "progress", Page: tc.page, Text: tc.text, At: float64(1795999004 + i)})
			if l = a.homeModel().Live; l == nil || l.Phase != tc.phase {
				t.Errorf("%s 的进度要显示 %q：%+v", tc.page, tc.phase, l)
			}
		}
	})
	t.Run("jobTitle", func(t *testing.T) {
		for _, c := range []struct {
			j    plugin.Job
			want string
		}{
			{plugin.Job{Kind: "hajime", Summary: "初 · 月村手毬\n第二行是细节"}, "初 · 月村手毬"},
			{plugin.Job{Kind: "daily"}, labels.Kind("daily")},
			{plugin.Job{Kind: "zzz-unknown"}, "zzz-unknown"},
		} {
			if got := jobTitle(c.j); got != c.want {
				t.Errorf("%+v：%q，要 %q", c.j, got, c.want)
			}
		}
	})
	for _, kind := range []string{"main-task", "story"} {
		t.Run("出错重开："+kind, func(t *testing.T) {
			f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"%s","state":"failed","started_at":%d,"ended_at":%d}]}`, kind, at(time.Hour), at(time.Hour))}
			a, run, _, _ := f.app(t)
			a.PollJobs()
			run.Drain()
			al := a.homeModel().Alert
			if al == nil || len(al.Next) == 0 || al.Next[0].Label != "开始培育" {
				t.Errorf("%s 出错要能直接开始培育：%+v", kind, al)
			}
		})
	}
	t.Run("没入口不画空卡", func(t *testing.T) {
		f := &homeFx{gameOK: true, only1: true}
		_, _, _, tt := f.app(t)
		start, ok := tt.AccessByRole(ui.RoleButton, "开始培育")
		if !ok {
			t.Fatalf("有的入口照画：%q", tt.Texts())
		}
		for _, x := range tt.AccessAll() { // 入口那一排只有开始培育一张卡（空卡的名字是卡里的「›」）
			if x.Role == ui.RoleButton && x.Name != "开始培育" && x.Bounds.Y == start.Bounds.Y {
				t.Errorf("画了一张空入口卡：%+v", x)
			}
		}
	})
}

// 11-30 critique P1-1：对话页标题栏右边写游戏连没连（没连上点了去检测）；有任务在跑时写跑到哪，点了去运行状态页。
func TestChatHeaderStatus(t *testing.T) {
	f := &homeFx{}
	a, _, _, tt := f.app(t)
	a.SetMode(ModeChat)
	tt.Frame()
	if err := plugintest.ClickButton(tt, "没连上游戏，点此检测连接"); err != nil {
		t.Fatalf("没连上要写在标题栏：%v %q", err, tt.Texts())
	}
	if f.probed != 1 {
		t.Errorf("点了去检测：%d", f.probed)
	}

	f2 := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[]}`, at(time.Minute))}
	a2, run, call2, t2 := f2.app(t)
	a2.SetMode(ModeChat)
	a2.PollJobs()
	run.Drain()
	t2.Frame()
	if err := plugintest.ClickButton(t2, "运行中 · 最近完成：相谈（查看运行状态）"); err != nil {
		t.Fatalf("在跑要写跑到哪：%v %q", err, t2.Texts())
	}
	t2.Frame()
	if a2.ui.panelPlugin != "cockpit" {
		t.Errorf("点了去运行状态：%q", a2.ui.panelPlugin)
	}
	for _, tc := range []struct {
		ready bool
		label string
	}{{false, "等待暂停"}, {true, "已暂停"}} {
		call2.resp["run status"] = ok(fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"paused","pause_ready":%t,"summary":"初","started_at":%d},"recent":[]}`, tc.ready, at(time.Minute)))
		call2.resp["run events"] = ok(fmt.Sprintf(`{"state":"paused","pause_ready":%t,"events":[]}`, tc.ready))
		a2.PollJobs()
		run.Drain()
		t2.Frame()
		if _, ok := t2.AccessByRole(ui.RoleButton, tc.label+" · 最近完成：相谈（查看运行状态）"); !ok {
			t.Fatalf("暂停状态没显示在对话顶栏：%s，%v", tc.label, t2.Texts())
		}
	}
}

// 11-30 critique P1-2：新对话页引导卡在输入框上面，第一张整行宽、带「开始」；属性写字不只靠颜色。
func TestWelcomeLeadStarter(t *testing.T) {
	f := &homeFx{gameOK: true}
	a, _, _, tt := f.app(t)
	a.SetMode(ModeChat)
	tt.Frame()
	start, ok1 := tt.AccessByRole(ui.RoleButton, "开始培育")
	daily, ok2 := tt.AccessByRole(ui.RoleButton, "领日常奖励")
	in, ok3 := tt.AccessByRole(ui.RoleTextField, "输入框")
	if !ok1 || !ok2 || !ok3 {
		t.Fatalf("新对话页：%q", tt.Texts())
	}
	if start.Bounds.W <= daily.Bounds.W+1 || start.Bounds.Y >= in.Bounds.Y || daily.Bounds.Y >= in.Bounds.Y {
		t.Errorf("第一张整行宽、引导卡在输入框上面：%v %v %v", start.Bounds, daily.Bounds, in.Bounds)
	}
	if !tt.HasText("开始") {
		t.Errorf("第一张带「开始」：%q", tt.Texts())
	}
}

// 任务在跑时新对话页第一张卡不带「开始」（开始不了，不占橙色主按钮）。
func TestWelcomeNoStartWhileRunning(t *testing.T) {
	f := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[]}`, at(time.Minute))}
	a, run, _, tt := f.app(t)
	a.SetMode(ModeChat)
	a.PollJobs()
	run.Drain()
	tt.Frame()
	for _, x := range tt.Texts() {
		if x == "开始" {
			t.Errorf("在跑时不该有「开始」：%q", tt.Texts())
		}
	}
}

// #276 审查：标题栏在检测中时是灰色文字（不是红色「点此检测」）；在跑时「开始培育」那张卡写原因；输入框空时发送键点不动。
func TestChatHeaderBusyAndWelcomeRunning(t *testing.T) {
	f := &homeFx{busy: true}
	a, _, _, tt := f.app(t)
	a.SetMode(ModeChat)
	tt.Frame()
	if !tt.HasText("没连上游戏") || tt.HasText("点此检测连接") {
		t.Errorf("检测中不催人点：%q", tt.Texts())
	}
	if b, ok := tt.AccessByRole(ui.RoleButton, "发送"); !ok || !b.Disabled {
		t.Error("输入框空时发送键点不动")
	}

	f2 := &homeFx{gameOK: true, status: fmt.Sprintf(`{"current":{"id":"j7","kind":"hajime","state":"running","summary":"初","started_at":%d},"recent":[]}`, at(time.Minute))}
	a2, run, _, t2 := f2.app(t)
	a2.SetMode(ModeChat)
	a2.PollJobs()
	run.Drain()
	t2.Frame()
	if !t2.HasText("任务进行中，跑完再开始") {
		t.Errorf("在跑时第一张卡写原因：%q", t2.Texts())
	}
}

// #454：首页「现在」和对话页顶栏用最新一条日志时去掉「[时间] [INFO] [模块]」前缀；回忆按片扫描的行按第几片 / 共几片画进度条。
func TestLogPhase(t *testing.T) {
	for _, c := range []struct {
		in, want string
		prog     float64
	}{
		{"[2026-12-08 10:20:00,000] [INFO] [hiro.produce.memory_picker] 回忆扫描 第 3 / 12 片（センス · H.I.F）：第 22 页，这片已读 134 张", "回忆扫描 第 3 / 12 片（センス · H.I.F）：第 22 页，这片已读 134 张", 0.25},
		{"回忆扫描 第 12 / 12 片（共通 · H.I.F）：读了 9 份", "回忆扫描 第 12 / 12 片（共通 · H.I.F）：读了 9 份", 1},
		{"回忆扫描 第 13 / 12 片（共通 · H.I.F）：读了 9 份", "回忆扫描 第 13 / 12 片（共通 · H.I.F）：读了 9 份", -1},
		{"[2026-12-08 10:20:00,000] [INFO] [hiro.produce.memory_picker] 回忆扫描：第 5 页，已读 33 格", "回忆扫描：第 5 页，已读 33 格", -1},
		{"一键全收集：第 5/5 步 回忆", "一键全收集：第 5/5 步 回忆", -1},
	} {
		got, prog := logPhase(c.in)
		if got != c.want || prog != c.prog {
			t.Errorf("%q → %q %v，要 %q %v", c.in, got, prog, c.want, c.prog)
		}
	}
}

// N70：库存没扫全时首页那一行准备状态里有「库存 · 偶像卡还没扫过 · 去扫描 ›」，点了去扫描；排在游戏、AI 模型后面。
// 第一次用（游戏没连上）的清单里它也在最后，主按钮仍是「检测连接」。
func TestHomeShowsStockHint(t *testing.T) {
	f := &homeFx{gameOK: true, stock: true}
	_, _, _, tt := f.app(t)
	if !tt.HasText("库存") || !tt.HasText("偶像卡还没扫过") {
		t.Fatalf("首页没有库存提示：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "去扫描 ›"); err != nil {
		t.Fatal(err)
	}
	if len(f.fixed) != 1 || f.fixed[0] != "去扫描" {
		t.Errorf("点「去扫描」：%v", f.fixed)
	}
	idx := func(tt *ui.Tester, s string) int {
		for i, x := range tt.Texts() {
			if x == s {
				return i
			}
		}
		return -1
	}
	if g, m, k := idx(tt, "游戏"), idx(tt, "AI 模型"), idx(tt, "库存"); !(g >= 0 && g < m && m < k) {
		t.Errorf("准备状态顺序：游戏 %d、AI 模型 %d、库存 %d", g, m, k)
	}

	f2 := &homeFx{stock: true}
	_, _, _, tt2 := f2.app(t)
	if !tt2.HasText("先连上游戏") || !tt2.HasText("库存（可以先跳过）") {
		t.Fatalf("第一次用：%q", tt2.Texts())
	}
	if err := plugintest.ClickButton(tt2, "检测连接"); err != nil {
		t.Fatal(err)
	}
	if f2.probed != 1 || len(f2.fixed) != 0 {
		t.Errorf("主按钮该是检测连接：probed %d fixed %v", f2.probed, f2.fixed)
	}
}
