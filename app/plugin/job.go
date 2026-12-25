package plugin

import (
	"fmt"
	"regexp"
	"sort"
	"strings"
)

// Job 是 `hiro run status` 里的一个任务。
type Job struct {
	ID         string         `json:"id"`
	Kind       string         `json:"kind"`
	Params     map[string]any `json:"params"`
	State      string         `json:"state"`
	Summary    string         `json:"summary"`
	StartedAt  float64        `json:"started_at"`
	EndedAt    *float64       `json:"ended_at"`
	ExitCode   *int           `json:"exit_code"`
	Reason     string         `json:"reason,omitempty"` // 出错原因（failed 时 CLI 从日志里挑的一句）
	PauseReady bool           `json:"pause_ready"`
	Pausable   *bool          `json:"pausable,omitempty"`
	// Degraded 是这个任务里没用上、换了做法的功能（CLI 结束时从结果文件 hiro.outcome 汇总，12-09 日志重构）
	Degraded []Degraded `json:"degraded,omitempty"`
	// Game / Segments / Segment（N126）：一局培育停了再续打会拆成几个任务。Game 是这一局的 trace 基名，Segments 是这一局按顺序的
	// 任务编号，Segment 是这个任务是第几段（从 1 数）。只有能续打的培育任务有；旧 CLI 没给时为空。
	Game     string   `json:"game,omitempty"`
	Segments []string `json:"segments,omitempty"`
	Segment  int      `json:"segment,omitempty"`
}

// Degraded 是一项没用上的功能：按「功能 + 换成的做法」合并，Why 是各种原因的次数，Where 是出处（第几层、哪一场）。
type Degraded struct {
	What     string         `json:"what"`
	Fallback string         `json:"fallback,omitempty"`
	Count    int            `json:"count"`
	Why      map[string]int `json:"why,omitempty"`
	Where    []string       `json:"where,omitempty"`
	WhereN   int            `json:"where_n,omitempty"` // 一共几处（CLI 只存前 20 处）
}

// JobEvent 是 `hiro run events` 的一条事件。
type JobEvent struct {
	Seq  int     `json:"seq"`
	T    float64 `json:"t"`
	Type string  `json:"type"`
	Text string  `json:"text"`
	At   float64 `json:"at,omitempty"` // 状态或步骤发生时刻；T 是服务写入事件的时刻。
	Step *int    `json:"step,omitempty"`
	// Turn / Turns 是培育日程走到第几步、一共几步（CLI 从培育状态和主数据给，#263；旧 CLI 没有，或总数未知时为 nil）。
	Turn   *int     `json:"turn,omitempty"`
	Turns  *int     `json:"turns,omitempty"`
	Page   string   `json:"page,omitempty"`
	Action string   `json:"action,omitempty"`
	Source string   `json:"source,omitempty"`
	Frame  string   `json:"frame,omitempty"`
	FrameT float64  `json:"frame_t,omitempty"`
	Notes  []string `json:"notes,omitempty"`
	Reason string   `json:"reason,omitempty"` // failed 事件带的出错原因
	// Exams 是 report 事件里每场考试的分数。
	Exams []ExamScore `json:"exams,omitempty"`
	// UsesHidden / HiddenNote：这一局用过画面上看不到的信息（如 gakumas-engine 的种子还原），成绩要单独统计、旁边标出 HiddenNote。
	UsesHidden bool   `json:"uses_hidden,omitempty"`
	HiddenNote string `json:"hidden_note,omitempty"`
}

// ExamScore 是一场考试的成绩。
type ExamScore struct {
	Label string   `json:"label"`
	Score *float64 `json:"score"`
}

// LiveStates 是还活着的任务状态。
var LiveStates = map[string]bool{"running": true, "paused": true, "takeover": true, "stopping": true}

// JobView 是宿主盯着的一个任务：基本信息 + 到目前为止的事件。
type JobView struct {
	Job    *Job
	State  string
	Events []JobEvent
	// Next 是下次 run events 的 --since。
	Next int
	// Loaded 是读到过一次事件。
	Loaded bool
	// Final 是任务结束之后成功读过一次事件（最后几步、成绩都拿到了），之后不再查。
	Final bool
}

// Copy 是一份独立的拷贝（后台线程读用）。
func (v *JobView) Copy() *JobView {
	if v == nil {
		return nil
	}
	c := *v
	if v.Job != nil {
		j := *v.Job
		c.Job = &j
	}
	c.Events = append([]JobEvent(nil), v.Events...)
	return &c
}

// Live 是任务还在跑。
func (v *JobView) Live() bool { return v != nil && LiveStates[v.State] }

// DisplayState 区分请求已提交与自动操作已停到检查点；不改变服务的任务状态。
func (v *JobView) DisplayState() string {
	if v.State == "paused" || v.State == "takeover" {
		if v.Job == nil || !v.Job.PauseReady {
			return "pausing"
		}
	}
	return v.State
}

// Steps 是事件里的步骤（type=step）。
func (v *JobView) Steps() []JobEvent {
	var out []JobEvent
	for _, e := range v.Events {
		if e.Type == "step" {
			out = append(out, e)
		}
	}
	return out
}

// LastFrame 是最近一张画面（步骤或 frame 事件带的截图路径）。
func (v *JobView) LastFrame() string {
	var path string
	var latest float64
	for i := len(v.Events) - 1; i >= 0; i-- {
		e := v.Events[i]
		if e.Frame == "" {
			continue
		}
		at := e.FrameT
		if at <= 0 {
			at = e.T
		}
		if path == "" || at > latest {
			path, latest = e.Frame, at
		}
	}
	return path
}

func (e JobEvent) OccurredAt() float64 {
	if e.At > 0 {
		return e.At
	}
	return e.T
}

// LatestEvent 按事件发生时间取满足条件的最新一条。
func (v *JobView) LatestEvent(match func(JobEvent) bool) JobEvent {
	var latest JobEvent
	for i := len(v.Events) - 1; i >= 0; i-- {
		e := v.Events[i]
		if (latest.Type == "" || e.OccurredAt() > latest.OccurredAt()) && match(e) {
			latest = e
		}
	}
	return latest
}

// Report 是最近一条 report 事件里的成绩（没有为 nil）。
func (v *JobView) Report() []ExamScore {
	for i := len(v.Events) - 1; i >= 0; i-- {
		if v.Events[i].Type == "report" && len(v.Events[i].Exams) > 0 {
			return v.Events[i].Exams
		}
	}
	return nil
}

// ReportHiddenNote 是最近一条 report 事件里的「用了隐藏信息」标注（用了种子还原时为「用了种子还原，战绩单独统计」；没用过为空）。
func (v *JobView) ReportHiddenNote() string {
	for i := len(v.Events) - 1; i >= 0; i-- {
		if e := v.Events[i]; e.Type == "report" {
			if e.HiddenNote == "" && e.UsesHidden {
				return "用了隐藏信息，战绩单独统计"
			}
			return e.HiddenNote
		}
	}
	return ""
}

var (
	logHead    = regexp.MustCompile(`^\[\d{4}-\d\d-\d\d [\d:,.]+\]\s*\[([A-Z]+)\]\s*\[[^\]]*\]\s*`)
	shotSuffix = regexp.MustCompile(`（截图在 [^）]*）\s*$`)
)

// FailReason 是出错停下的原因（不是 failed 时为空）：任务上记的 → failed 事件带的 → 日志里最后一条「停下：」/ ERROR
// （旧任务的 failed 事件没带原因，和 CLI 的 failure_reason 同一套规则）。
func (v *JobView) FailReason() string {
	if v == nil || v.State != "failed" {
		return ""
	}
	if v.Job != nil && v.Job.Reason != "" {
		return v.Job.Reason
	}
	stop, errLine := "", ""
	for _, e := range v.Events {
		switch {
		case e.Type == "failed" && e.Reason != "":
			return e.Reason
		case e.Type != "log":
		case strings.HasPrefix(strings.TrimSpace(e.Text), "停下："):
			stop = strings.TrimPrefix(strings.TrimSpace(e.Text), "停下：")
		default:
			if m := logHead.FindStringSubmatchIndex(e.Text); m != nil {
				if lv := e.Text[m[2]:m[3]]; lv == "ERROR" || lv == "CRITICAL" {
					errLine = e.Text[m[1]:]
				}
			}
		}
	}
	why := stop
	if why == "" {
		why = errLine
	}
	why = strings.TrimSpace(shotSuffix.ReplaceAllString(why, ""))
	if r := []rune(why); len(r) > 160 {
		why = string(r[:159]) + "…"
	}
	return why
}

// isOtherWhy：CLI 把种类太多的原因并成的「其他 N 种原因」（hiro.outcome._other）。
func isOtherWhy(w string) bool {
	return strings.HasPrefix(w, "其他 ") && strings.HasSuffix(w, " 种原因")
}

// DegradedLines 是这个任务没用上的功能，一项一行：
// 「出牌搜索没用上 9 次，改用 uinet：原因（6 次）；原因（2 次）等（tower-3、tower-4 等 5 处）」。原因最多列 2 种、出处最多 4 个。
func (v *JobView) DegradedLines() []string {
	if v == nil || v.Job == nil || len(v.Job.Degraded) == 0 {
		return nil
	}
	out := make([]string, 0, len(v.Job.Degraded))
	for _, d := range v.Job.Degraded {
		line := fmt.Sprintf("%s没用上 %d 次", d.What, d.Count)
		if d.Fallback != "" {
			line += "，改用 " + d.Fallback
		}
		whys := make([]string, 0, len(d.Why))
		for w := range d.Why {
			if strings.TrimSpace(w) != "" {
				whys = append(whys, w)
			}
		}
		sort.SliceStable(whys, func(i, j int) bool {
			if oi, oj := isOtherWhy(whys[i]), isOtherWhy(whys[j]); oi != oj { // 「其他 N 种原因」放最后（同 outcome._is_other）
				return oj
			}
			if d.Why[whys[i]] != d.Why[whys[j]] {
				return d.Why[whys[i]] > d.Why[whys[j]]
			}
			return whys[i] < whys[j]
		})
		if len(whys) > 0 {
			parts := make([]string, 0, 2)
			for _, w := range whys[:min(2, len(whys))] {
				if len(whys) > 1 {
					w = fmt.Sprintf("%s（%d 次）", w, d.Why[w])
				}
				parts = append(parts, w)
			}
			line += "：" + strings.Join(parts, "；")
			if len(whys) > 2 {
				line += "等"
			}
		}
		if n := max(d.WhereN, len(d.Where)); len(d.Where) > 0 {
			where := strings.Join(d.Where[:min(4, len(d.Where))], "、")
			if n > 4 {
				where += fmt.Sprintf(" 等 %d 处", n)
			}
			line += "（" + where + "）"
		}
		out = append(out, line)
	}
	return out
}

// DoneText 是做完时的结果说明（结束事件的文字，如日常的「活動費：领了…；竞赛：打了 5 场…」）；只有「完成」两个字或没做完时为空。
// 11-25 Windows：日常只显示「完成」，看不出每项做了什么，像是什么都没领。
func (v *JobView) DoneText() string {
	if v == nil || v.State != "done" {
		return ""
	}
	for i := len(v.Events) - 1; i >= 0; i-- {
		if e := v.Events[i]; e.Type == "done" {
			if t := strings.TrimSpace(e.Text); t != "完成" {
				return t
			}
			return ""
		}
	}
	return ""
}
