package shell

import (
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 首页的数据（home.go 的 HomeModel）从 App 现有的状态算：准备状态来自插件的 Checks（设置插件：游戏连接、AI 模型），
// 在跑 / 上一局来自 PollJobs，待确认来自对话里还在等的确认卡，两个入口来自插件的 Starters。只读，不发命令。

// failedFresh 是上一局出错后多久之内首页还提醒（之后只在「最近」里）。
const failedFresh = 24 * time.Hour

func sortedRecent(js []plugin.Job) []plugin.Job {
	out := append([]plugin.Job{}, js...)
	sort.SliceStable(out, func(i, j int) bool { return out[i].StartedAt > out[j].StartedAt })
	return out
}

// homeWhen 把时间写成「今天 10:12」「昨天 21:40」「11-28」。
func homeWhen(now time.Time, ts float64) string {
	if ts <= 0 {
		return ""
	}
	t := time.Unix(int64(ts), 0).In(now.Location())
	y, m, d := now.Date()
	today := time.Date(y, m, d, 0, 0, 0, 0, now.Location())
	switch {
	case !t.Before(today):
		return "今天 " + t.Format("15:04")
	case !t.Before(today.AddDate(0, 0, -1)):
		return "昨天 " + t.Format("15:04")
	}
	return t.Format("01-02")
}

func homeElapsed(now time.Time, start float64) string {
	if start <= 0 {
		return ""
	}
	d := now.Sub(time.Unix(int64(start), 0))
	if d < time.Minute {
		return "不到 1 分钟"
	}
	if d < time.Hour {
		return fmt.Sprintf("%d 分钟", int(d.Minutes()))
	}
	return fmt.Sprintf("%d 小时 %d 分", int(d.Hours()), int(d.Minutes())%60)
}

func jobTitle(j plugin.Job) string {
	if t := labels.Title(j.Summary); t != "" { // 和通知、对局卡同一种写法（#262 审查）
		return t
	}
	if k := labels.Kind(j.Kind); k != "" {
		return k
	}
	return j.Kind
}

// produceKinds 是培育类任务（出错后「重新开始」走「开始培育」弹窗）。
var produceKinds = map[string]bool{"hif": true, "hajime": true, "nia": true, "tower": true, "main-task": true, "story": true}

// homeModel 是首页现在要画的东西。
func (a *App) homeModel() *HomeModel {
	now := a.d.Now()
	m := &HomeModel{Title: WelcomeTitle, State: HomeIdle}
	if g := a.reg.Greeting(a); g != "" {
		for _, part := range strings.Split(g, " · ") {
			if part = strings.TrimSpace(part); part != "" {
				m.Chips = append(m.Chips, part)
			}
		}
	}
	for _, ch := range a.reg.Checks(a) {
		hc := HomeCheck{Name: ch.Name, Value: ch.Value, OK: ch.OK, Option: ch.Option, Fix: ch.Fix, Busy: ch.Busy}
		if ch.Run != nil {
			run := ch.Run
			hc.DoFix = func() { run(a) }
		}
		m.Checks = append(m.Checks, hc)
	}
	// 两个入口：开始培育、领日常奖励（插件的 Starters；没有时按顺序取前两个）
	acts := a.HomeActions()
	entry := func(x HomeAction) HomeEntry {
		run := x.Run
		return HomeEntry{Label: x.Label, Sub: x.Sub, Art: x.Art, Icon: x.Icon, Do: func() { run(a) }}
	}
	for _, x := range acts {
		switch x.Label {
		case "开始培育":
			m.Start = entry(x)
			m.Idol = HomeIdol{Art: x.Art}
		case "领日常奖励":
			m.Daily = entry(x)
		}
	}
	if m.Start.Label == "" && len(acts) > 0 {
		m.Start = entry(acts[0])
	}
	if m.Daily.Label == "" && len(acts) > 1 {
		m.Daily = entry(acts[1])
	}
	if m.Daily.Icon == nil && m.Daily.Art == "" {
		m.Daily.Icon = kit.IcSparkles
	}
	// 最近（不含在跑的）
	for _, j := range a.recent {
		if j.ID == a.live || plugin.LiveStates[j.State] {
			continue
		}
		at := j.StartedAt
		if j.EndedAt != nil {
			at = *j.EndedAt
		}
		id := j.ID
		m.Recent = append(m.Recent, HomeRecent{Label: jobTitle(j), Kind: j.Kind, State: j.State, When: homeWhen(now, at),
			Open: func() { a.OpenPanel("cockpit", "job:"+id) }})
		if len(m.Recent) == 3 {
			break
		}
	}

	defer homeTitleAndTask(m)
	switch {
	case a.live != "":
		m.State = HomeRunning
		m.Live = a.homeLive(now)
		// 主角换成这局的画面；上一局的卡面、名字不配这一局，去掉
		m.Idol = HomeIdol{}
		if m.Live != nil {
			m.Idol.Frame = m.Live.frame
		}
		hint := "任务进行中，跑完再开始"
		m.Start.Hint, m.Daily.Hint = hint, "任务进行中，可以先勾选要做的项"
	case a.homePending() != nil:
		m.State, m.Alert = HomePending, a.homePending()
	case a.homeFailed(now) != nil:
		m.State, m.Alert = HomeFailed, a.homeFailed(now)
	default:
		for _, ch := range m.Checks {
			if !ch.OK && !ch.Option && ch.Fix != "" {
				m.State = HomeSetup
				m.Start.Hint, m.Daily.Hint = "先连上游戏", "先连上游戏"
				break
			}
		}
	}
	return m
}

// homeLive 是在跑的那局：最近一步写成「第 N 步 · 页面」+ 那一步的理由；最新的画面当主角。
func (a *App) homeLive(now time.Time) *HomeLive {
	v := a.Job(a.live)
	l := &HomeLive{Progress: -1, State: v.State, Open: func() { a.OpenPanel("cockpit", "job:"+a.live) }}
	if v.Job != nil {
		l.Title, l.Elapsed = jobTitle(*v.Job), homeElapsed(now, v.Job.StartedAt)
	} else {
		l.Title = "任务进行中"
	}
	// 最新的一步优先（#262 审查：更新的 log 事件原来会先占住「现在」，这一步的页面 / 理由要等下一步才出来）；没有步时用最新的日志
	var step, log *plugin.JobEvent
	for i := len(v.Events) - 1; i >= 0; i-- {
		e := &v.Events[i]
		if l.frame == "" && e.Frame != "" {
			l.frame = e.Frame
		}
		if step == nil && e.Type == "step" {
			step = e
		}
		if log == nil && e.Type == "log" && e.Text != "" {
			log = e
		}
		if l.frame != "" && step != nil {
			break
		}
	}
	switch {
	case step != nil:
		l.Phase, l.Progress = stepPhase(*step)
		l.Detail, l.Source = step.Text, step.Source
	case log != nil:
		l.Phase = log.Text
	default:
		l.Phase = "刚开始，等第一步"
	}
	return l
}

// stepPhase 是一步的「跑到哪了」：日程进度在 1 ≤ turn ≤ turns 时写「第 9 / 13 步 · 页面」和进度（0..1），
// 否则（旧 CLI 没有、总数未知、数不对）只写「现在：页面」、进度 -1（#262 审查：14 / 13、0、只有 turn 都不画分母和条）。
func stepPhase(e plugin.JobEvent) (string, float64) {
	page := labels.Page(e.Page)
	if e.Turn != nil && e.Turns != nil && *e.Turn >= 1 && *e.Turn <= *e.Turns {
		return fmt.Sprintf("第 %d / %d 步 · %s", *e.Turn, *e.Turns, page), float64(*e.Turn) / float64(*e.Turns)
	}
	return "现在：" + page, -1
}

// homePending 是对话里还在等你确认的事（页面上发起的会直接弹确认框，不算在这里）。
func (a *App) homePending() *HomeAlert {
	n, first, thread := 0, "", (*Thread)(nil)
	for _, t := range a.threads {
		for _, msg := range t.Messages {
			for _, card := range msg.Cards {
				if !a.waiting(card) {
					continue
				}
				if auto, _ := card["auto"].(string); auto != "" {
					continue
				}
				n++
				if first == "" {
					p, _ := pendingOf(card)
					first, thread = p.Summary, t
				}
			}
		}
	}
	if n == 0 {
		return nil
	}
	al := &HomeAlert{Title: fmt.Sprintf("有 %d 件事等你确认", n)}
	if first != "" {
		al.Reason = "AI 助手准备做：" + first
	}
	if thread != nil {
		al.When = "在 AI 助手对话「" + thread.Title + "」里"
		id := thread.ID
		al.Next = []HomeAct{{Label: "去确认", Do: func() { a.Select(id); a.SetMode(ModeChat) }}}
	}
	return al
}

// homeFailed 是上一局出错（最近一个结束的任务出错、24 小时内、没点过「知道了」）。
func (a *App) homeFailed(now time.Time) *HomeAlert {
	var last *plugin.Job
	for i := range a.recent {
		if !plugin.LiveStates[a.recent[i].State] {
			last = &a.recent[i]
			break
		}
	}
	if last == nil || (last.State != "failed" && last.State != "lost") || a.homeSeen[last.ID] {
		return nil
	}
	at := last.StartedAt
	if last.EndedAt != nil {
		at = *last.EndedAt
	}
	if now.Sub(time.Unix(int64(at), 0)) > failedFresh {
		return nil
	}
	j := *last
	al := &HomeAlert{Title: jobTitle(j) + "没做完", Reason: j.Reason, When: homeWhen(now, at) + " 停下"}
	if al.Reason == "" {
		al.Reason = "原因在运行状态页的过程里"
	}
	var again HomeAct
	for _, x := range a.HomeActions() {
		run := x.Run
		switch {
		case j.Kind == "daily" && x.Label == "领日常奖励":
			again = HomeAct{Label: "重新领日常奖励", Do: func() { run(a) }}
		case produceKinds[j.Kind] && x.Label == "开始培育":
			again = HomeAct{Label: "开始培育", Do: func() { run(a) }}
		}
	}
	if again.Label != "" {
		al.Next = append(al.Next, again)
	}
	if th := a.analysisOf[j.ID]; th != nil && a.hasThread(th) { // 设计：页面开的任务出错，出错卡上放「看 AI 分析」（终审 2 I1）
		id := th.ID
		al.Next = append(al.Next, HomeAct{Label: "看 AI 分析", Do: func() { a.Select(id); a.SetMode(ModeChat) }})
	}
	al.Next = append(al.Next,
		HomeAct{Label: "查看出错经过", Do: func() { a.OpenPanel("cockpit", "job:"+j.ID) }},
		HomeAct{Label: "知道了", Do: func() {
			if a.homeSeen == nil {
				a.homeSeen = map[string]bool{}
			}
			a.homeSeen[j.ID] = true
		}})
	return al
}

// homeTitleAndTask 按状态写标题和状态行的「任务」一项（11-30 改后 critique 第 3、4 轮）：
// 标题写这个状态独有的信息（任务名、什么没做完、几件事等确认），下面的卡不再重复这一句；「任务」只在空闲时写（别的状态主卡已经写了）。
func homeTitleAndTask(m *HomeModel) {
	switch m.State {
	case HomeSetup:
		m.Title = "先把游戏连上"
		if len(m.Recent) > 0 {
			m.Title = "游戏没连上"
		}
	case HomeRunning:
		m.Title = "任务进行中"
		if m.Live != nil && m.Live.Title != "" {
			m.Title, m.Live.Title = "正在跑："+m.Live.Title, ""
		}
	case HomeFailed:
		if m.Alert != nil {
			m.Title, m.Alert.Title = m.Alert.Title, "出错原因"
		}
	case HomePending:
		if m.Alert != nil {
			m.Title, m.Alert.Title = m.Alert.Title, ""
		}
	default:
		m.Task = HomeCheck{Name: "任务", Value: "没有任务在跑", OK: true}
	}
}
