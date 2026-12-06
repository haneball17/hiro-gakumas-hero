package shell

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 设计 2026-12-04「出错时自动分析」：任务出错、通用助手开着、配了模型 → 自动问一轮 AI（每个任务只一次）；
// 没模型 / 关了通用助手 / AI 出错 → 贴固定修复建议（hiro job advise）。

type askLog struct{ texts []string }

func (l *askLog) ask(reply string, err error) Asker {
	return func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		l.texts = append(l.texts, text)
		return Reply{Text: reply}, err
	}
}

const failedStatus = `{"current":null,"recent":[{"id":"j7","kind":"hajime","state":"failed","summary":"初 · 月村手毬","reason":"SELECT_DRINK：饮料候选都没认出","started_at":1}]}`

func failJob(a *App, call *fakeCall, run *SyncRunner) {
	a.PollJobs()
	run.Drain()
	call.resp["run status"] = ok(failedStatus)
	call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
}

func advise() hiroapi.Result {
	return ok(`{"job":"j7","matches":[{"id":"game_images","why":"识别用的游戏原图没装全","fix":"去「设置 → 运行环境」点「重装运行环境」"}]}`)
}

func autoApp(t *testing.T, reply string, askErr error, model, assistant bool) (*App, *fakeCall, *SyncRunner, *askLog) {
	t.Helper()
	call := liveCall("running")
	call.resp["job advise j7"] = advise()
	log := &askLog{}
	a, run := newTestApp(newMem(), call, log.ask(reply, askErr), nil)
	a.d.HasModel = func() bool { return model }
	a.d.AssistantOn = func() bool { return assistant }
	return a, call, run, log
}

func texts(th *Thread) string {
	var b strings.Builder
	for _, m := range th.Messages {
		b.WriteString(m.Text + "\n")
	}
	return b.String()
}

func TestFailedChatJobAutoAnalyzedOnce(t *testing.T) {
	a, call, run, log := autoApp(t, "饮料没认出来是因为原图没装全。", nil, true, true)
	th := a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if len(log.texts) != 1 || !strings.Contains(log.texts[0], "j7") || !strings.Contains(log.texts[0], "饮料候选都没认出") {
		t.Fatalf("出错后应自动问一次 AI，带任务编号和原因：%q", log.texts)
	}
	if !strings.Contains(texts(th), "原图没装全") {
		t.Fatalf("AI 的分析应贴回原对话：%q", texts(th))
	}
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	if len(log.texts) != 1 {
		t.Fatalf("同一个任务只自动分析一次：%d", len(log.texts))
	}
}

func TestFailedPageJobGetsAnalysisThread(t *testing.T) {
	a, call, run, log := autoApp(t, "分析结果", nil, true, true)
	failJob(a, call, run)
	if len(log.texts) != 1 {
		t.Fatalf("对话外的任务也要分析：%q", log.texts)
	}
	var th *Thread
	for _, x := range a.Threads() {
		if x.Title == "出错分析 · 初 · 月村手毬" {
			th = x
		}
	}
	if th == nil || !strings.Contains(texts(th), "分析结果") {
		t.Fatalf("应新建「出错分析 · 任务名」对话放分析：%+v", a.Threads())
	}
	found := false
	for _, ts := range a.toasts {
		if ts.Action == "看 AI 分析" {
			found = true
			ts.OnAction()
		}
	}
	if !found || a.Current() != th {
		t.Fatalf("提示条上要有「看 AI 分析」，点了切到那个对话：%+v", a.toasts)
	}
}

func TestFailedJobFixedAdviceWithoutModel(t *testing.T) {
	a, call, run, log := autoApp(t, "", nil, false, true)
	th := a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if len(log.texts) != 0 {
		t.Fatalf("没配模型不该问 AI：%q", log.texts)
	}
	if s := texts(th); !strings.Contains(s, "原图没装全") || !strings.Contains(s, "重装运行环境") {
		t.Fatalf("没模型时贴固定修复建议：%q", s)
	}
}

func TestFailedJobFixedAdviceWhenAssistantOffOrAIErrors(t *testing.T) {
	a, call, run, log := autoApp(t, "", nil, true, false)
	th := a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if len(log.texts) != 0 || !strings.Contains(texts(th), "重装运行环境") {
		t.Fatalf("关了通用助手：不问 AI、贴固定建议：%q %q", log.texts, texts(th))
	}
	b, call2, run2, log2 := autoApp(t, "", errors.New("模型服务返回异常"), true, true)
	th2 := b.NewThread()
	ownJob(b, "j7")
	failJob(b, call2, run2)
	if len(log2.texts) != 1 || !strings.Contains(texts(th2), "重装运行环境") {
		t.Fatalf("AI 出错时退回固定建议：%q %q", log2.texts, texts(th2))
	}
}

// 页面模式开的任务（run 卡在页面记录里，owner == a.pages）出错：没模型 / 关了通用助手时固定建议出在提示条上，
// 不能被 postAdviceOr 当成真对话写进不显示的页面记录里（审查 #375）
func TestFailedPageJobFixedAdviceOnToast(t *testing.T) {
	for _, tc := range []struct {
		name         string
		model, onAst bool
	}{{"no model", false, true}, {"assistant off", true, false}} {
		a, call, run, log := autoApp(t, "", nil, tc.model, tc.onAst)
		a.pages.Messages = append(a.pages.Messages, &Message{ID: "m1", Role: "agent", Cards: []plugin.Card{{"type": "run", "jobId": "j7"}}})
		failJob(a, call, run)
		if len(log.texts) != 0 {
			t.Fatalf("%s：不该问 AI：%q", tc.name, log.texts)
		}
		found := false
		for _, ts := range a.toasts {
			if strings.Contains(ts.Title, "原图没装全") && strings.Contains(ts.Title, "重装运行环境") {
				found = true
			}
		}
		if !found {
			t.Fatalf("%s：页面模式的任务出错，提示条上要有固定建议：%+v", tc.name, a.toasts)
		}
		if strings.Contains(texts(a.pages), "原图没装全") {
			t.Fatalf("%s：固定建议不该写进页面记录：%q", tc.name, texts(a.pages))
		}
	}
}

// Q3 安全边界：自动分析仅做只读诊断，生成的修复卡即使在「全自动」档位下也必须等玩家手动点击确认。
func TestAutoAnalysisCardsFollowPermission(t *testing.T) {
	for _, tc := range []struct {
		perm string
		auto bool
	}{{PermAll, false}, {PermAsk, false}} {
		call := liveCall("running")
		call.resp["confirm p9"] = ok(`{"job":{"id":"j8","kind":"scan-memories"}}`)
		pend := map[string]any{"id": "p9", "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
		ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
			return Reply{Text: "原图没装全，先重扫：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
		}
		a, run := newTestApp(newMem(), call, ask, nil)
		a.d.HasModel = func() bool { return true }
		a.d.AssistantOn = func() bool { return true }
		a.d.Permission = func() string { return tc.perm }
		a.NewThread()
		ownJob(a, "j7")
		failJob(a, call, run)
		if call.called("confirm p9") != tc.auto {
			t.Fatalf("权限 %s：自动开始应为 %v，调用 %v", tc.perm, tc.auto, call.calls)
		}
	}
}

// 防循环（原终审 C1 的担心）：自动开始的修复任务自己又出错了，那一轮分析给的卡等玩家点，不再自动开始
func TestAutoFixThatFailsAgainWaitsForPlayer(t *testing.T) {
	call := liveCall("running")
	call.resp["confirm p9"] = ok(`{"job":{"id":"j8","kind":"scan-memories"}}`)
	n := 0
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		n++
		id := fmt.Sprintf("p%d", 8+n)
		pend := map[string]any{"id": id, "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
		return Reply{Text: "再扫一次：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	a, run := newTestApp(newMem(), call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	a.d.Permission = func() string { return PermAll }
	a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if call.called("confirm p9") {
		t.Fatalf("Q3 安全边界：第一次修复卡也应等玩家点击确认：%v", call.calls)
	}
	c9 := findConfirm(a, "p9")
	if c9 == nil {
		t.Fatalf("未找到 p9 确认卡")
	}
	a.resolve(a.threads[0].Messages[len(a.threads[0].Messages)-1], c9, "confirm")
	run.Drain()
	if !call.called("confirm p9") {
		t.Fatalf("玩家点击确认后应启动修复任务 j8：%v", call.calls)
	}
	call.resp["run status"] = ok(`{"current":{"id":"j8","kind":"scan-memories","state":"running","summary":"扫描回忆","started_at":2},"recent":[]}`)
	call.resp["run events"] = ok(`{"state":"running","events":[]}`)
	for i := 0; i < 2; i++ {
		a.PollJobs()
		run.Drain()
	}
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j8","kind":"scan-memories","state":"failed","summary":"扫描回忆","reason":"设筛选出错","started_at":2}]}`)
	call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
	if n != 2 {
		t.Fatalf("修复任务出错也应分析一次：%d", n)
	}
	if call.called("confirm p10") {
		t.Fatalf("自动开始的修复又出错：这次的卡要等玩家点：%v", call.calls)
	}
	if c := findConfirm(a, "p10"); c == nil || c["status"] != "waiting" {
		t.Fatalf("第二轮的修复卡应停在等确认：%+v", c)
	}
}

// 终审 I4：AI 调用失败、对照表也没命中时，分析对话不能是空的：写明 AI 没分析成功的原因和下一步
func TestAnalysisThreadNotEmptyWhenAIFailsAndNoAdvice(t *testing.T) {
	a, call, run, _ := autoApp(t, "", errors.New("模型账户余额不足"), true, true)
	call.resp["job advise j7"] = ok(`{"job":"j7","matches":[]}`)
	failJob(a, call, run)
	var th *Thread
	for _, x := range a.Threads() {
		if strings.HasPrefix(x.Title, "出错分析") {
			th = x
		}
	}
	if th == nil || !strings.Contains(texts(th), "AI 分析没成功") || !strings.Contains(texts(th), "余额不足") {
		t.Fatalf("分析对话应写明 AI 没分析成功及原因：%v", a.Threads())
	}
}

// 终审 M2：设计要求缺省把出错画面交给模型——分析提示里让 AI 先看 job_frame
func TestAnalysisPromptLooksAtFrameFirst(t *testing.T) {
	p := analysisPrompt("j7", "初", "饮料候选都没认出", false)
	if !strings.Contains(p, "先用 job_frame") {
		t.Fatalf("提示里应先看出错画面：%q", p)
	}
}

// CodeRabbit #375：分析还在跑时玩家删了那个对话，回来的分析 / 固定建议不能把它存回去（重开程序后又冒出来）
func TestAnalysisDroppedWhenThreadDeleted(t *testing.T) {
	for _, model := range []bool{true, false} {
		call := liveCall("running")
		call.resp["job advise j7"] = advise()
		mem := newMem()
		var a *App
		ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
			for _, x := range a.Threads() {
				a.DeleteThread(x.ID)
			}
			return Reply{Text: "分析结果"}, nil
		}
		var run *SyncRunner
		a, run = newTestApp(mem, call, ask, nil)
		a.d.HasModel = func() bool { return model }
		a.d.AssistantOn = func() bool { return true }
		th := a.NewThread()
		ownJob(a, "j7")
		if !model {
			// 固定建议那条路：查表在后台，查的时候玩家删了对话
			call.hook = func(args []string) {
				if len(args) > 1 && args[0] == "job" && args[1] == "advise" {
					a.DeleteThread(th.ID)
				}
			}
		}
		failJob(a, call, run)
		for _, x := range a.Threads() {
			if x.ID == th.ID {
				t.Fatalf("model=%v：删掉的对话又回来了", model)
			}
		}
		if _, ok := mem.files[th.ID]; ok {
			t.Fatalf("model=%v：删掉的对话又被存回去了", model)
		}
	}
}

// CodeRabbit #375：「看 AI 分析」打开新建的分析对话时分析还在跑，对话不能是空的（会画成普通欢迎页）：
// 先放一条「正在分析」占位，模型回复 / 兜底建议回来后换成最终内容；不占全局 busy
func TestAnalysisThreadShowsPlaceholderWhileRunning(t *testing.T) {
	type seen struct {
		welcome bool
		busy    bool
		text    string
		hist    int
	}
	cases := []struct {
		name   string
		reply  string
		err    error
		advice bool
		want   string
	}{
		{"reply", "分析结果", nil, true, "分析结果"},
		{"ai error falls back to advice", "", errors.New("模型服务返回异常"), true, "重装运行环境"},
		{"ai error no advice", "", errors.New("模型账户余额不足"), false, "AI 分析没成功"},
		{"empty reply", "", nil, true, "重装运行环境"},
	}
	for _, tc := range cases {
		call := liveCall("running")
		call.resp["job advise j7"] = advise()
		if !tc.advice {
			call.resp["job advise j7"] = ok(`{"job":"j7","matches":[]}`)
		}
		var a *App
		var mid seen
		ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
			for _, ts := range a.toasts {
				if ts.Action == "看 AI 分析" {
					ts.OnAction() // 玩家这时点了「看 AI 分析」
				}
			}
			mid = seen{a.welcomeMode(), a.Busy(), texts(a.Current()), len(history)}
			return Reply{Text: tc.reply}, tc.err
		}
		var run *SyncRunner
		a, run = newTestApp(newMem(), call, ask, nil)
		a.d.HasModel = func() bool { return true }
		a.d.AssistantOn = func() bool { return true }
		failJob(a, call, run)
		if mid.welcome || mid.busy || !strings.Contains(mid.text, "正在分析") || !strings.Contains(mid.text, "初 · 月村手毬") {
			t.Fatalf("%s：分析没完成时对话里要有「正在分析」占位、不是欢迎页、不占 busy：%+v", tc.name, mid)
		}
		th := a.Current()
		if th == nil || !strings.HasPrefix(th.Title, "出错分析") {
			t.Fatalf("%s：应停在分析对话：%+v", tc.name, th)
		}
		if s := texts(th); strings.Contains(s, "正在分析") || !strings.Contains(s, tc.want) || len(th.Messages) != 1 {
			t.Fatalf("%s：完成后占位要被最终内容换掉（%q）：%q", tc.name, tc.want, s)
		}
	}
}

// 占位只是界面状态：不进模型历史、不存盘（玩家在分析期间往这个对话发消息触发存盘时，重开程序后不能永远停在「分析中」）
func TestAnalysisPlaceholderNotInHistoryOrSaved(t *testing.T) {
	call := liveCall("running")
	call.resp["job advise j7"] = advise()
	mem := newMem()
	var a *App
	var th *Thread
	var saved string
	ask := func(ctx context.Context, _ []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		th = a.threads[0]
		a.addTo(th, "user", "顺便问一句", nil) // 玩家在分析期间往这个对话发了消息
		a.save(th)
		saved = string(mem.files[th.ID])
		for _, h := range history(th) {
			if strings.Contains(h.Content, "正在分析") {
				saved += "HISTORY"
			}
		}
		return Reply{Text: "分析结果"}, nil
	}
	var run *SyncRunner
	a, run = newTestApp(mem, call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	failJob(a, call, run)
	if strings.Contains(saved, "正在分析") || strings.Contains(saved, "HISTORY") {
		t.Fatalf("占位不该进历史或存盘：%q", saved)
	}
}

// 终审 2 I1：设计要求页面开的任务出错时，首页出错卡上有「看 AI 分析」（提示条 20 秒就没了，玩家回来时要能找到）
func TestHomeFailedCardLinksAnalysis(t *testing.T) {
	a, call, run, _ := autoApp(t, "分析结果", nil, true, true)
	failJob(a, call, run)
	al := a.homeFailed(time.Unix(100, 0))
	if al == nil {
		t.Fatal("应有出错卡")
	}
	var open func()
	for _, x := range al.Next {
		if x.Label == "看 AI 分析" {
			open = x.Do
		}
	}
	if open == nil {
		t.Fatalf("出错卡上应有「看 AI 分析」：%+v", al.Next)
	}
	open()
	if a.Current() == nil || !strings.HasPrefix(a.Current().Title, "出错分析") {
		t.Fatalf("点了应打开分析对话：%+v", a.Current())
	}
	// 分析对话删掉以后不再给这个入口
	a.DeleteThread(a.Current().ID)
	for _, x := range a.homeFailed(time.Unix(100, 0)).Next {
		if x.Label == "看 AI 分析" {
			t.Fatal("分析对话删了，入口也该没了")
		}
	}
}

// 终审 2 M3：自动分析这一轮带「只诊断」标记（接口类模型据此只给查询工具）；玩家自己发的消息不带
func TestAutoAnalysisMarksDiagnosisOnly(t *testing.T) {
	var marks []bool
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		marks = append(marks, plugin.DiagnosisOnly(ctx))
		return Reply{Text: "好"}, nil
	}
	call := liveCall("running")
	call.resp["job advise j7"] = advise()
	a, run := newTestApp(newMem(), call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	failJob(a, call, run)
	a.Send("你好")
	run.Drain()
	if len(marks) != 2 || !marks[0] || marks[1] {
		t.Fatalf("自动分析带标记、玩家消息不带：%v", marks)
	}
}

// CodeRabbit #383：合并确认卡里排队开始的后几项也要记成「自动开始的修复」，它们再出错时同样等玩家点
func TestQueuedAutoFixJobsAreRecorded(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{
		"run start write-formation": {OK: true, Data: []byte(`{"pending":{"id":"p9","command":"run start","summary":"写编成","access":"read"}}`), Pending: &hiroapi.Pending{ID: "p9", Command: "run start", Summary: "写编成", Access: "read"}},
		"confirm p9":                ok(`{"job":{"id":"j9","kind":"write-formation"}}`),
	}}
	a, run := newTestApp(newMem(), call, nil, nil)
	a.d.Permission = func() string { return PermAll }
	th := a.NewThread()
	card := plugin.Card{"type": "confirm", "status": "confirmed", "analysisFix": true, "auto": PermAll}
	m := a.addTo(th, "agent", "修复", []plugin.Card{card})
	a.startQueued(th, m, card, pend("p2", "write-formation", "写编成").Map())
	run.Drain()
	if !call.called("confirm p9") || !a.autoFixJobs["j9"] {
		t.Fatalf("排队开始的修复任务应记下来：%v %v", call.calls, a.autoFixJobs)
	}
}

// findConfirm 在所有对话里找 pending id 为 pid 的确认卡。
func findConfirm(a *App, pid string) plugin.Card {
	for _, th := range a.Threads() {
		for _, m := range th.Messages {
			for _, c := range m.Cards {
				if c["type"] != "confirm" {
					continue
				}
				if pm := pendingMap(c["pending"]); pm != nil && pm["id"] == pid {
					return c
				}
			}
		}
	}
	return nil
}

// autoFixScenario：全自动档，j7 出错 → 分析给修复卡 p9 → 自动开始 j8。返回 app、call、run、对话存储和问了几次。
func autoFixScenario(t *testing.T, mem *memThreads) (*App, *fakeCall, *SyncRunner, *int) {
	t.Helper()
	call := liveCall("running")
	call.resp["confirm p9"] = ok(`{"job":{"id":"j8","kind":"scan-memories"}}`)
	n := new(int)
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		*n++
		id := fmt.Sprintf("p%d", 8+*n)
		pend := map[string]any{"id": id, "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
		return Reply{Text: "再扫一次：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	a, run := newTestApp(mem, call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	a.d.Permission = func() string { return PermAll }
	a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if call.called("confirm p9") {
		t.Fatalf("Q3 安全边界：第一次修复卡也应等玩家点击确认：%v", call.calls)
	}
	c9 := findConfirm(a, "p9")
	if c9 == nil {
		t.Fatalf("未找到 p9 确认卡")
	}
	a.resolve(a.threads[0].Messages[len(a.threads[0].Messages)-1], c9, "confirm")
	run.Drain()
	if !call.called("confirm p9") {
		t.Fatalf("玩家点击确认后应启动修复任务 j8：%v", call.calls)
	}
	return a, call, run, n
}

func j8RunsThenFails(a *App, call *fakeCall, run *SyncRunner) {
	call.resp["run status"] = ok(`{"current":{"id":"j8","kind":"scan-memories","state":"running","summary":"扫描回忆","started_at":2},"recent":[]}`)
	call.resp["run events"] = ok(`{"state":"running","events":[]}`)
	for i := 0; i < 2; i++ {
		a.PollJobs()
		run.Drain()
	}
	call.resp["run status"] = ok(`{"current":null,"recent":[{"id":"j8","kind":"scan-memories","state":"failed","summary":"扫描回忆","reason":"设筛选出错","started_at":2}]}`)
	call.resp["run events"] = ok(`{"state":"failed","events":[]}`)
	for i := 0; i < 3; i++ {
		a.PollJobs()
		run.Drain()
	}
}

// #383 复审 M1：自动修复的标记跟着确认卡存盘，桌面程序重开后修复任务再出错，照样等玩家点
func TestAutoFixGuardSurvivesRestart(t *testing.T) {
	mem := newMem()
	_, call, _, _ := autoFixScenario(t, mem)
	n := 0
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		n++
		pend := map[string]any{"id": "p20", "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
		return Reply{Text: "再扫一次：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	b, run := newTestApp(mem, call, ask, nil) // 重开：内存里的记录没了，只剩存盘的对话
	b.d.HasModel = func() bool { return true }
	b.d.AssistantOn = func() bool { return true }
	b.d.Permission = func() string { return PermAll }
	j8RunsThenFails(b, call, run)
	if n != 1 {
		t.Fatalf("重开后 j8 出错也应分析一次：%d", n)
	}
	if call.called("confirm p20") {
		t.Fatalf("重开后自动修复又出错：卡要等玩家点：%v", call.calls)
	}
}

// #383 复审 M2：自动修复又出错的那一轮，提示词告诉模型这次的修复卡会等玩家点，回复别写「会直接开始」
func TestRetryAnalysisPromptSaysCardsWait(t *testing.T) {
	if p := analysisPrompt("j8", "扫描回忆", "设筛选出错", true); !strings.Contains(p, "上一次自动开始的修复又出错") || !strings.Contains(p, "等玩家点") {
		t.Fatalf("重试那一轮的提示词应说明卡要等玩家点：%q", p)
	}
	if p := analysisPrompt("j7", "初", "x", false); strings.Contains(p, "上一次自动开始的修复又出错") {
		t.Fatalf("第一次分析不该有这句：%q", p)
	}
}

// #383 复审 M3：排队项退成手动确认时，新卡带上 analysisFix（玩家之后调高档位让它自动开始时，也会被记成自动修复）
func TestQueuedFallbackCardKeepsAnalysisFix(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{
		"run start write-formation": {OK: true, Data: []byte(`{"pending":{"id":"p9","command":"run start","summary":"写编成","access":"write"}}`), Pending: &hiroapi.Pending{ID: "p9", Command: "run start", Summary: "写编成", Access: "write"}},
	}}
	a, run := newTestApp(newMem(), call, nil, nil)
	a.d.Permission = func() string { return PermRead }
	th := a.NewThread()
	card := plugin.Card{"type": "confirm", "status": "confirmed", "analysisFix": true, "auto": PermRead}
	m := a.addTo(th, "agent", "修复", []plugin.Card{card})
	a.startQueued(th, m, card, pend("p2", "write-formation", "写编成").Map())
	run.Drain()
	c := findConfirm(a, "p9")
	if c == nil || c["status"] != "waiting" || c["analysisFix"] != true {
		t.Fatalf("退成手动确认的新卡应带 analysisFix 并等确认：%+v", c)
	}
}

// #383 复审 M4：普通对话里的卡按全自动开始，不记成自动修复
func TestPlainAutoStartNotRecordedAsAutoFix(t *testing.T) {
	call := &fakeCall{resp: map[string]hiroapi.Result{"confirm p5": ok(`{"job":{"id":"j5","kind":"scan-memories"}}`)}}
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		pend := map[string]any{"id": "p5", "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
		return Reply{Text: "好", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	a, run := newTestApp(newMem(), call, ask, nil)
	a.d.Permission = func() string { return PermAll }
	a.Send("扫一下回忆")
	run.Drain()
	run.Drain()
	if !call.called("confirm p5") || a.isAutoFixJob("j5") {
		t.Fatalf("普通卡全自动开始、不记成自动修复：%v %v", call.calls, a.autoFixJobs)
	}
}

// #383 复审 M4：中间档（只读自动）下要写游戏的修复卡等玩家点
func TestAnalysisWriteCardWaitsUnderReadTier(t *testing.T) {
	call := liveCall("running")
	pend := map[string]any{"id": "p9", "command": "hiro run start write-formation", "summary": "写编成", "expires_at": 4102444800, "access": "write"}
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		return Reply{Text: "写回编成：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	a, run := newTestApp(newMem(), call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	a.d.Permission = func() string { return PermRead }
	a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if call.called("confirm p9") {
		t.Fatalf("只读自动档下写操作的修复卡应等玩家点：%v", call.calls)
	}
}

// #383 复审 M4：玩家自己点开的修复任务不记成自动修复（玩家在场），它再出错时下一轮按档位走
func TestPlayerClickedFixNotRecorded(t *testing.T) {
	call := liveCall("running")
	call.resp["confirm p9"] = ok(`{"job":{"id":"j8","kind":"scan-memories"}}`)
	pend := map[string]any{"id": "p9", "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		return Reply{Text: "重扫：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	a, run := newTestApp(newMem(), call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	a.d.Permission = func() string { return PermAsk }
	a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	var m *Message
	var c plugin.Card
	for _, th := range a.Threads() {
		for _, x := range th.Messages {
			for _, y := range x.Cards {
				if y["type"] == "confirm" {
					m, c = x, y
				}
			}
		}
	}
	if c == nil {
		t.Fatal("应有修复卡")
	}
	a.resolve(m, c, "confirm")
	run.Drain()
	if !call.called("confirm p9") || a.isAutoFixJob("j8") {
		t.Fatalf("玩家点开的修复不记成自动修复：%v %v", call.calls, a.autoFixJobs)
	}
}

// CodeRabbit #390：分析进行中才得知出错的任务是自动修复（开始的回执晚到）——贴卡时再查一次，卡照样等玩家点
func TestAutoFixMarkCheckedAgainWhenPostingCards(t *testing.T) {
	call := liveCall("running")
	var a *App
	pend := map[string]any{"id": "p9", "command": "hiro run start scan-memories", "summary": "扫描回忆", "expires_at": 4102444800, "access": "read"}
	ask := func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
		a.autoFixJobs = map[string]bool{"j7": true} // 分析期间回执到了
		return Reply{Text: "重扫：", Cards: []plugin.Card{{"type": "confirm", "status": "waiting", "pending": pend}}}, nil
	}
	var run *SyncRunner
	a, run = newTestApp(newMem(), call, ask, nil)
	a.d.HasModel = func() bool { return true }
	a.d.AssistantOn = func() bool { return true }
	a.d.Permission = func() string { return PermAll }
	a.NewThread()
	ownJob(a, "j7")
	failJob(a, call, run)
	if call.called("confirm p9") {
		t.Fatalf("贴卡时已知是自动修复：卡要等玩家点：%v", call.calls)
	}
	if c := findConfirm(a, "p9"); c == nil || c["status"] != "waiting" {
		t.Fatalf("修复卡应贴出并停在等确认：%+v", c)
	}
	found := false
	for _, th := range a.Threads() {
		if strings.Contains(texts(th), "这次的修复要你点确认") {
			found = true
		}
	}
	if !found {
		t.Fatal("模型回复没提要确认时，补一句说明为什么要点确认")
	}
}
