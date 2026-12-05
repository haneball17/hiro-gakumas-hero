package shell

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/usagelog"
)

// 任务出错时自动分析（设计 2026-12-04「出错时自动分析」）：
//   - 通用助手开着、配了模型：自动问一轮 AI（不用玩家发消息），让它按 diagnose-job 查清原因、给修复步骤；
//   - 没模型、关了通用助手、AI 出错：贴常见失败对照表里查到的固定建议（hiro job advise）。
//
// 每个任务只做一次：notify 本来就只在任务从「活着」变成出错时调一次（a.notified 记着）；重开程序后结束的任务不会再变成出错。
// 在对话里开的任务，分析贴回原对话；页面按钮、命令行开的没有所属对话，新建「出错分析 · 任务名」对话，提示条上给「看 AI 分析」。

// afterFailure 在出错消息之后调；owner 是任务所属的对话（nil 或页面记录 = 没有）。
func (a *App) afterFailure(owner *Thread, id, name, why string) {
	if !a.hasModel() || !a.assistantOn() {
		// 只贴固定建议时不新建对话：外部发起的任务照旧不进对话（11-25 review），建议出在提示条上
		a.postAdvice(owner, id)
		return
	}
	th, hist := owner, []Turn(nil)
	if owner == nil || owner == a.pages {
		th = a.analysisThread(name)
		if a.analysisOf == nil {
			a.analysisOf = map[string]*Thread{}
		}
		a.analysisOf[id] = th // 首页出错卡上的「看 AI 分析」（终审 2 I1）
	} else {
		hist = history(owner)
	}
	a.analyze(th, hist, id, name, why)
}

// analysisThread 新建「出错分析 · 任务名」对话（不切过去），提示条上给「看 AI 分析」。
func (a *App) analysisThread(name string) *Thread {
	now := a.d.Now()
	// 占位：玩家这时点「看 AI 分析」进来，对话不能是空的（空对话会画成普通欢迎页）；结果回来时由 clearPending 换掉
	hold := &Message{ID: uid("m", now), Role: "agent", Text: "正在分析任务「" + name + "」出错的原因…", Cards: []plugin.Card{}, At: now.UnixMilli(), Pending: true}
	t := &Thread{ID: uid("t", now), Title: "出错分析 · " + name, Messages: []*Message{hold}, UpdatedAt: now.UnixMilli()}
	a.threads = append([]*Thread{t}, a.threads...)
	a.toasts = append(a.toasts, ui.Toast{Title: "AI 正在分析「" + name + "」出错的原因", Timeout: 20 * time.Second,
		Action: "看 AI 分析", OnAction: func() { a.Select(t.ID); a.SetMode(ModeChat) }})
	return t
}

// analysisPrompt：retry 为真时，出错的这个任务本身是上一次自动开始的修复，这一轮的修复卡等玩家点（#383 复审 M2）。
func analysisPrompt(id, name, why string, retry bool) string {
	if strings.TrimSpace(why) == "" {
		why = "（没有写原因）"
	}
	note := ""
	if retry {
		note = "\n注意：这个任务是上一次自动开始的修复又出错了。这一轮给的修复卡不会自动开始、会等玩家点，回复里别说「会直接开始」，说明为什么要玩家确认。"
	}
	return note + fmt.Sprintf("任务 %s（%s）刚刚出错停下了，出错原因：%s\n"+
		"请先用 job_frame 看出错时的游戏画面（玩家关了「出错分析附截图」时它会拒绝，就改看 job_show），再用 job_advise 查常见原因，必要时用 job_show、doctor 查清楚；"+
		"用玩家听得懂的话说明原因，并给出修复步骤（要动游戏的修复会出确认卡，按玩家设的对话权限档决定直接开始还是等玩家点）。", id, name, why)
}

// analyze 在后台问一轮 AI，回复贴进 th；AI 出错时退回固定建议。
func (a *App) analyze(th *Thread, hist []Turn, id, name, why string) {
	ask, run, reg := a.d.Ask, a.d.Run, a.reg
	snap := a.snapshotHost()
	retry := a.isAutoFixJob(id)
	text := analysisPrompt(id, name, why, retry)
	run.Go(func() func() {
		extra := plugin.Gather(a.ctx, reg, snap, a.d.Now(), plugin.ContextTimeout)
		var tools []string
		reply, err := safeAsk(ask, plugin.WithDiagnosisOnly(usagelog.WithThread(a.ctx, th.ID)), hist, text, extra, func(n, summary string) {
			line := n
			if summary != "" {
				line += " · " + summary
			}
			tools = append(tools, line)
		})
		return func() {
			if !a.hasThread(th) {
				return // 分析期间玩家删了这个对话：不再写回（CodeRabbit #375）
			}
			if err != nil || strings.TrimSpace(reply.Text) == "" && len(reply.Cards) == 0 {
				why := "模型没有回答"
				if err != nil {
					why = err.Error()
				}
				// 对照表也没命中时，这条说明就是对话里唯一的内容：不能留空对话（终审 I4）
				// 占位留到兜底建议查完（异步）再换，postAdviceOr 里清
				a.postAdviceOr(th, id, "AI 分析没成功（"+strings.TrimSuffix(why, "。")+"）。可以在这里直接问，或去「运行状态」看出错时的画面。")
				return
			}
			a.clearPending(th)
			cards := tidyCards(reply.Cards)
			text, late := reply.Text, !retry && a.isAutoFixJob(id) // late：分析期间才到的回执，模型不知道卡要等玩家点（CodeRabbit #390）
			manual := false
			for _, c := range cards {
				if c["type"] != "confirm" {
					continue
				}
				// 12-04 用户：修复卡按对话权限档走（全自动就直接开始）。防循环：出错的这个任务本身就是自动开始的修复时，等玩家点
				c["analysisFix"] = true
				if retry || late { // 贴卡时再查一次
					c["manual"] = true
					manual = true
				}
			}
			if late && manual {
				text = strings.TrimSpace(text) + "\n\n（出错的这个任务是上一次自动开始的修复，又没成功；为了不反复自动重试，这次的修复要你点确认。）"
			}
			m := a.addTo(th, "agent", text, cards)
			m.Tools = tools
			a.save(th)
		}
	})
}

// postAdvice 查常见失败对照表（hiro job advise），命中了就贴一条「可能的原因 / 怎么修」（th 为 nil 或页面记录时出在提示条上）。
func (a *App) postAdvice(th *Thread, id string) { a.postAdviceOr(th, id, "") }

// postAdviceOr 同 postAdvice；对照表没命中、或查不了时贴 fallback（空则什么都不贴）。
func (a *App) postAdviceOr(th *Thread, id, fallback string) {
	call := a.d.Call
	a.d.Run.Go(func() func() {
		ctx, cancel := context.WithTimeout(a.ctx, 15*time.Second)
		defer cancel()
		r := call(ctx, []string{"job", "advise", id})
		var d struct {
			Matches []struct {
				Why string `json:"why"`
				Fix string `json:"fix"`
			} `json:"matches"`
		}
		text := fallback
		if r.OK && json.Unmarshal(r.Data, &d) == nil && len(d.Matches) > 0 {
			m := d.Matches[0]
			text = "可能的原因：" + strings.TrimSuffix(m.Why, "。") + "。\n\n怎么修：" + strings.TrimSuffix(m.Fix, "。") + "。"
		}
		return func() {
			if th != nil && th != a.pages {
				a.clearPending(th) // 不管有没有建议，占位都要撤掉，不能永远停在「分析中」
			}
			if text == "" {
				return
			}
			if th == nil || th == a.pages { // 外部发起或页面模式开的任务：没有真对话，用提示条
				a.toastFor(text, nil)
				return
			}
			if !a.hasThread(th) {
				return
			}
			a.addTo(th, "agent", text, nil)
			a.save(th)
		}
	})
}

// clearPending 撤掉对话里的占位消息（「正在分析…」），结果马上就贴进来。
func (a *App) clearPending(th *Thread) {
	kept := th.Messages[:0]
	for _, m := range th.Messages {
		if !m.Pending {
			kept = append(kept, m)
		}
	}
	th.Messages = kept
}

// hasThread：th 还在对话列表里（没被玩家删掉）。
func (a *App) hasThread(th *Thread) bool {
	for _, t := range a.threads {
		if t == th {
			return true
		}
	}
	return false
}
