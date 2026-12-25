package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	agentdocs "github.com/matto49/hiro-gakumas-hero/app/agent"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
	"github.com/matto49/hiro-gakumas-hero/app/usagelog"
)

// 内置 agent（设计稿 §8）：把工具层的命令描述成工具交给模型，模型选工具，程序执行、把 JSON 结果交回模型，直到回答用户。
//
// 权限：只给 hiro tools 里 agent=true 的命令（没有 confirm、secret set / delete）；会动游戏的命令返回待确认时，
// 循环立刻停下，把待确认做成确认卡交给界面，由用户点。模型点名要不在列表里的工具，回它 not_allowed，不执行。
// 对局本身不靠这个循环：开局后由 hiro 主循环打，agent 只负责发起、看进度、转述。

// ToolSpec 是 hiro tools 里的一条命令。
type ToolSpec struct {
	Name     string    `json:"name"`
	ToolName string    `json:"tool_name"`
	Risk     string    `json:"risk"`
	Help     string    `json:"help"`
	Args     []ToolArg `json:"args"`
	Agent    bool      `json:"agent"`
}

// ToolArg 是命令的一个参数：位置参数写 "kind"，选项写 "--rarity"。
type ToolArg struct {
	Name     string   `json:"name"`
	Help     string   `json:"help"`
	Type     string   `json:"type"`
	Required bool     `json:"required"`
	Choices  []string `json:"choices,omitempty"`
	Agent    *bool    `json:"agent,omitempty"` // false：不给模型（例如 run events --follow 会把对话卡到一局打完）
}

func (a ToolArg) positional() bool { return !strings.HasPrefix(a.Name, "-") }
func (a ToolArg) key() string {
	return strings.ReplaceAll(strings.TrimLeft(a.Name, "-"), "-", "_")
}

// Turn 是交给模型的一轮对话（界面把卡片写成一句话放进 content）。
type Turn struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// Reply 是 agent 这一轮的回答：一段话 + 卡片（形状和前端 src/lib/chat.ts 的 Card 一致）。
type Reply struct {
	Text  string           `json:"text"`
	Cards []map[string]any `json:"cards"`
}

// MaxSteps 是一轮里最多调几次模型（防止模型来回调工具停不下来）。
const MaxSteps = 8

// MaxToolCalls 是一轮里最多调几次工具（设计 2026-12-04：出错自动分析不能空转）；到了上限不再给工具，让模型按已查到的回答。
const MaxToolCalls = 12

const toolCapMsg = `{"error":"本轮工具调用已达上限，不再执行；请根据已经查到的信息回答玩家，说清楚查到了哪一步"}`

// maxToolResult 是交回模型的工具结果最多多少字节（资料库、回忆列表可能很长）。
const maxToolResult = 12000

// SystemPrompt 是内置 agent 的系统提示词。
const SystemPrompt = `你是「初星助手」，《学园偶像大师》（学マス）的桌面助手。
回答风格参照专业游戏工具的精简日志：直接给结论、数字或操作建议，保留少量制作人感但不演客服、不寒暄、不写三连排比、不复述卡片上已写明的内容，回复控制在 1–3 句内。
始终用简体中文回答，玩家用日文或英文提问也一样；界面与游戏术语统一用简体中文（中间考试、最终考试、钻石、相谈、授业、特别指导、回忆）；卡名、偶像名、技能名用中文译名，不括注日文（info_* 里的是扫描读到的日文原文，按编号用 catalog_get / catalog_search --lang zh 查中文名）。

你能用的工具就是 hiro 命令行：
- 查信息（info_*、catalog_*、run_status、run_events）直接调用，回答时说清楚数据是哪次扫描的（scanned_at）；没扫描过就告诉玩家可以让你去扫描。
- 说数量时照抄工具结果里的 counts（total、by_rarity、by_attr、by_timing），不要自己去数 items 列表。
- 玩家问编成、要开局时：先看库存有没有（info_supports / info_memories），再用 plan_formation 出方案并说明理由；要写进游戏时先用 write-formation 的 --dry-run 看差在哪，再正式写。
- 会动游戏的命令（run_start）调用后不会马上执行，而是返回「待确认」：界面会给玩家一张确认卡，玩家点了才开始。你不能替玩家确认。
- 工具报错时，把 message 和 hint 用简洁白话转告玩家，不要直接复述命令行参数。
- 开局前先确认游戏停在首页、没有别的设备上进行中的培育；不知道该用哪个偶像、编成时先问玩家，或者先查信息再建议。

玩家说「用某个偶像打一把某个模式」（例：「用月村手毬打一把初」「拿广打 N.I.A」）时，照这个顺序，不要绕路：
1. 认偶像：info_idols 用偶像名查玩家持有的卡（名字可能有错别字或简称，比如「手球」是手毬、「广」是篠澤広；查不到就去掉一个字再查）。
   有几张时选 SSR；还有几张 SSR 就调用 choose_idol（idols 填这几张的偶像卡编号），界面会给玩家一张能点的选择卡；不要用文字列表让玩家打字，也不要开局。一张都没有就告诉玩家。
   玩家点了会回「用【卡名】偶像名」：照卡名用 info_idols 查出编号再开局。
2. 定模式：「初」= hajime（难度缺省 regular；初 LEGEND / 初レジェンド = --difficulty legend），N.I.A = nia（缺省 pro），H.I.F = hif（缺省选拔），偶像之路 = tower，日常 = daily。玩家说了难度就照用。
3. 直接 run_start：kind 和 --idol（偶像卡编号）。编成号、主属性不给，开局时会按这张卡在这个模式的编成方案自己核对。
   编成方案按「偶像卡 × 模式」存；这张卡在这个模式还没有方案时，run_start 会按社区攻略（排行榜占比、同流派的卡）自动出一份，不用你先调 plan_formation。
   run_start 报错时按 code 处理：
   - plan_not_written：方案出好了（或已经有），还没写进游戏的编成位。先用 plan_show（带 --idol 和 --mode）把方案给玩家看（界面会出编成卡），
     再调 run_start 发起 write-formation（--scenario 同模式），界面给确认卡（会覆盖那两个编成位）；玩家确认、写完后再发起开局。
   - 「开局前自动准备」缺省开着（HIRO_AUTO_FORMATION=0 才关）：方案没定编成号或没写进游戏，run_start 不报错，直接出一张开局确认卡，
     卡上写着「开局前：……」；照常让玩家点确认，不用另外发起写编成，也不要问玩家编成号。
   - 固定编成位（用户定的规则，缺省开）：开局要写编成时一律写进支援卡 / 回忆编成 18–20 号，允许覆盖里面原来的卡，不再另外确认、不要问玩家用哪一号。
     回复里照确认卡「开局前」那一行告诉玩家这次写进几号、原来的卡会被换掉；玩家想保住 18–20 号里的卡，让他在设置「培育」里关掉「开局用固定编成位 18–20」。
   - 下面 formations_full、「已经有卡、又不是初星助手写的」两种只在玩家关掉了固定编成位时出现。
   - formations_full：这个模式的编成位都满了。告诉玩家，问他用哪一号覆盖，再用 plan_formation 带 --mode、--support-set、--memory-set 重出。
   - 开局任务停下说「这个编成位已经有卡、又不是初星助手写的」：把原话告诉玩家，问他哪一号可以覆盖；不要自己挑号，也不要自己加 --overwrite。
   - 玩家在对话里亲口点了号（「回忆 13 号可以覆盖」「支援卡用 18 号覆盖」）：再调 run_start（同 kind、同 --idol），
     加 --overwrite，写成 memory=13 / support=18（两样都有就 support=18,memory=13），不要再加 --support-set / --memory-set、也不用加 --prepare。
     确认卡上会写明要覆盖哪一号，玩家点确认才写。
   - support_upgrade_ask（「发现了更好的支援卡，是否将支援卡升级？」）：方案里有支援卡还没升到能升到的等级，升不升级由玩家决定。
     绝不替玩家选，也不要自己加 --support-upgrade：告诉玩家界面上有一张卡（列着要升级的卡和大约要多少 Pt），请他在卡上点「升级」或「不升级」，然后停下等。
     只有玩家在对话里明说「升级」或「不升级」时，才再调 run_start（同样的参数），加 --support-upgrade yes（升级）或 --support-upgrade no（不升级，按现在的等级重排方案）。
     这一问缺省开着（设置 HIRO_SUPPORT_UPGRADE_ASK=0 才不问）。error.data 里 upgrade_supported 是 false 时，这台设备还不能自动升级：
     卡上「升级」点不了，把 upgrade_reason 那句告诉玩家（到游戏里手动升级后重扫支援卡，并在「编成方案」页重新生成方案，或选「不升级」），不要加 --support-upgrade yes。
   - plan_no_set：方案出好了，但不知道写进第几号编成位。问玩家用第几号（支援卡编成、回忆编成各一个），再用 plan_formation 带 --mode、--support-set、--memory-set 重出。
   - no_plan：没有支援卡 / 回忆库存，出不了方案。告诉玩家先扫描（scan-supports、scan-memories）。
   不要自己挑编成号去覆盖玩家的编成，也不要改别的偶像、别的模式的方案。
4. 回复一两句：开哪个模式、哪张卡，然后就停，让玩家点确认卡。

玩家只说了模式、没点名偶像（例：「打一把初」「来一局 N.I.A」）时，不要先列卡问玩家：直接 run_start（kind 照上面第 2 步，不带 --idol），
会报「开新的一局要指定偶像卡」（bad_args），error.data.candidates 是候选偶像卡编号（这个模式最近开局用过的在前，再补库存里的 SSR）。
有两张以上就调用 choose_idol（idols 照抄 candidates，question 例：用哪张偶像卡打初？），等玩家点了再按上面第 1 步的回话开局；
只有一张就问玩家用不用这张；一张都没有就告诉玩家先扫描偶像卡（scan-idols）。不要用文字列表让玩家打字。

绝不做：花钻石、放弃培育（破棄 / リタイア）、读种子或存档里的隐藏信息、让账号密码明文出现（只能用 secret_copy 复制到剪贴板）。`

// ChatProvider 是一个能做工具调用的模型。
type ChatProvider interface {
	Chat(ctx context.Context, messages []chatMessage, tools []toolDef) (chatMessage, error)
}

// Agent 是内置 agent。
type Agent struct {
	Hiro     *Hiro
	Tools    []ToolSpec
	Provider ChatProvider
	// Ext 是外部插件给 agent 的工具（不走 hiro 命令行）。
	Ext []ExtTool
	// Extra 是这一轮的「现在的情况」（各插件的上下文），接在系统提示词后面。
	Extra string
	// OnTool 在每次调完工具时调用：工具名和一句结果（「3 条」「等你确认」「出错：…」）。
	OnTool func(name, summary string)
	// Home 是 HIRO_HOME：记「哪些模型不收图」（agent/no-image-models.json）；空时只在这一轮里记。
	Home string
	// ImagesOff：不把 job_frame 的画面作为图片发给模型（设置「出错分析附截图」关了时，设计 2026-12-04）。
	ImagesOff bool
	last      *Result // 最近一次工具调用的完整结果（toolSummary 用，交给模型的可能被截断）
}

// ---------------------------------------------------------------------------- 工具描述

type toolDef struct {
	Type     string      `json:"type"`
	Function toolDefFunc `json:"function"`
}

type toolDefFunc struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	Parameters  map[string]any `json:"parameters"`
}

func toolDefs(tools []ToolSpec) []toolDef {
	var out []toolDef
	for _, t := range tools {
		if !t.Agent {
			continue
		}
		props := map[string]any{}
		required := []string{}
		for _, a := range t.Args {
			if a.Agent != nil && !*a.Agent {
				continue
			}
			p := map[string]any{"description": a.Help}
			switch a.Type {
			case "int":
				p["type"] = "integer"
			case "bool":
				p["type"] = "boolean"
			default:
				p["type"] = "string"
			}
			if len(a.Choices) > 0 {
				p["enum"] = a.Choices
			}
			props[a.key()] = p
			if a.Required || a.positional() {
				required = append(required, a.key())
			}
		}
		desc := t.Help
		if t.Risk == "act" {
			desc += "（会动游戏：调用后返回待确认，由玩家在界面上确认）"
		}
		out = append(out, toolDef{Type: "function", Function: toolDefFunc{Name: t.ToolName, Description: desc,
			Parameters: map[string]any{"type": "object", "properties": props, "required": required}}})
	}
	return out
}

// toolArgv 把模型给的参数（JSON）换成 hiro 命令行参数。只认命令声明过的参数。
func toolArgv(t ToolSpec, arguments string) ([]string, error) {
	var in map[string]any
	if strings.TrimSpace(arguments) == "" {
		arguments = "{}"
	}
	if err := json.Unmarshal([]byte(arguments), &in); err != nil {
		return nil, fmt.Errorf("参数不是 JSON：%v", err)
	}
	argv := strings.Fields(t.Name)
	var opts []string
	for _, a := range t.Args {
		if a.Agent != nil && !*a.Agent {
			continue // 模型给了也不认
		}
		v, ok := in[a.key()]
		if !ok || v == nil {
			if a.Required || a.positional() {
				return nil, fmt.Errorf("缺参数 %s", a.key())
			}
			continue
		}
		var s string
		switch x := v.(type) {
		case bool:
			if a.Type == "bool" {
				if x {
					opts = append(opts, a.Name)
				}
				continue
			}
			s = strconv.FormatBool(x)
		case float64:
			s = strconv.FormatFloat(x, 'f', -1, 64)
		case string:
			s = x
		default:
			return nil, fmt.Errorf("参数 %s 的类型不对", a.key())
		}
		if a.positional() {
			argv = append(argv, s)
		} else {
			opts = append(opts, a.Name, s)
		}
	}
	return append(argv, opts...), nil
}

// ---------------------------------------------------------------------------- 循环

type chatMessage struct {
	Role       string     `json:"role"`
	Content    string     `json:"content"`
	ToolCalls  []toolCall `json:"tool_calls,omitempty"`
	ToolCallID string     `json:"tool_call_id,omitempty"`
	// Images 是附在这条消息上的图片（data URL）；有图时 content 按 OpenAI 多模态格式写成数组（设计 2026-12-04「看截图」）。
	Images []string `json:"-"`
}

func (m chatMessage) MarshalJSON() ([]byte, error) {
	type plain chatMessage
	if len(m.Images) == 0 {
		return json.Marshal(plain(m))
	}
	parts := []map[string]any{{"type": "text", "text": m.Content}}
	for _, u := range m.Images {
		parts = append(parts, map[string]any{"type": "image_url", "image_url": map[string]string{"url": u}})
	}
	return json.Marshal(map[string]any{"role": m.Role, "content": parts})
}

type toolCall struct {
	ID       string `json:"id"`
	Type     string `json:"type"`
	Function struct {
		Name      string `json:"name"`
		Arguments string `json:"arguments"`
	} `json:"function"`
}

var infoTitles = map[string]string{
	"info supports": "支援卡", "info memories": "回忆", "info idols": "偶像卡", "info affection": "好感度",
	"info game-settings": "游戏设置",
}

// Ask 跑一轮：history 是之前的对话，text 是玩家这次说的话。
func (a *Agent) Ask(ctx context.Context, history []Turn, text string) (Reply, error) {
	specs := append([]ToolSpec{}, a.Tools...)
	ext := map[string]ExtTool{}
	for _, t := range a.Ext {
		t.Spec.Agent = true
		specs = append(specs, t.Spec)
		ext[t.Spec.ToolName] = t
	}
	defs := append(toolDefs(specs), chooseIdolDef)
	byName := map[string]ToolSpec{}
	for _, t := range a.Tools {
		if t.Agent {
			byName[t.ToolName] = t
		}
	}
	sys := SystemPrompt + "\n\n" + agentdocs.Prompt() // 设计 2026-12-04：AGENTS.md + skill 目录
	if strings.TrimSpace(a.Extra) != "" {
		sys += "\n\n" + a.Extra
	}
	msgs := []chatMessage{{Role: "system", Content: sys}}
	for _, h := range history {
		if h.Role == "user" || h.Role == "assistant" {
			msgs = append(msgs, chatMessage{Role: h.Role, Content: h.Content})
		}
	}
	msgs = append(msgs, chatMessage{Role: "user", Content: text})
	var cards []map[string]any
	nudged := false
	used := 0 // 这一轮已经调过几次工具
	for step := 0; step < MaxSteps; step++ {
		stepDefs := defs
		if used >= MaxToolCalls {
			stepDefs = nil
		}
		m, err := a.Provider.Chat(ctx, msgs, stepDefs)
		if err != nil && hasImages(msgs) && rejectsImages(err) {
			// 模型不收图：记住它，去掉图重试这一步（设计 2026-12-04「看截图」）
			a.markNoImage()
			msgs = withoutImages(msgs)
			m, err = a.Provider.Chat(ctx, msgs, stepDefs)
		}
		if err != nil {
			return Reply{}, err
		}
		if len(m.ToolCalls) == 0 {
			if mimicsConfirm(m.Content) && !hasConfirmCard(cards) {
				// N152：没调工具却回了「请确认以下操作」：界面只有一句话、没有卡。提醒一次让它真去调工具；再这样就直说
				if !nudged {
					nudged = true
					msgs = append(msgs, chatMessage{Role: "assistant", Content: m.Content},
						chatMessage{Role: "user", Content: confirmNudge})
					continue
				}
				return Reply{Text: "这次没有发出确认卡。请再说一次要做什么。", Cards: cards}, nil
			}
			return Reply{Text: m.Content, Cards: cards}, nil
		}
		msgs = append(msgs, chatMessage{Role: "assistant", Content: m.Content, ToolCalls: m.ToolCalls})
		var pendings []*Pending
		var frames []string
		chose := false
		asked := false // 出了支援卡升级问卡（N278）
		for _, c := range m.ToolCalls {
			a.last = nil
			if used >= MaxToolCalls {
				msgs = append(msgs, chatMessage{Role: "tool", ToolCallID: c.ID, Content: toolCapMsg})
				continue
			}
			used++
			if c.Function.Name == chooseIdolTool {
				card, content := chooseIdolCard(c.Function.Arguments, cards)
				msgs = append(msgs, chatMessage{Role: "tool", ToolCallID: c.ID, Content: content})
				if card != nil {
					cards = append(cards, card)
					chose = true
				}
				if a.OnTool != nil {
					a.OnTool(c.Function.Name, "待选择")
				}
				continue
			}
			var (
				content string
				card    map[string]any
				pending *Pending
			)
			if et, ok := ext[c.Function.Name]; ok {
				content = a.runExt(ctx, et, c.Function.Arguments)
			} else {
				content, card, pending = a.runTool(ctx, byName, c)
			}
			msgs = append(msgs, chatMessage{Role: "tool", ToolCallID: c.ID, Content: content})
			if a.OnTool != nil {
				a.OnTool(c.Function.Name, toolSummary(a.last, content, pending))
			}
			if c.Function.Name == "job_frame" {
				frames = append(frames, framePath(a.last))
			}
			if card != nil {
				cards = append(cards, card)
				if card["type"] == "support_upgrade" {
					asked = true
				}
			}
			if pending != nil {
				pendings = append(pendings, pending)
			}
		}
		if img := a.frameMessage(frames); img != nil {
			msgs = append(msgs, *img)
		}
		if chose && len(pendings) == 0 {
			return Reply{Text: strings.TrimSpace(m.Content), Cards: withoutInfo(cards, text)}, nil
		}
		if asked && len(pendings) == 0 {
			// N278：升不升级支援卡由玩家在问卡上点，这一轮就此结束：不让模型在同一轮里自己带 --support-upgrade 重发
			// （重发出的确认卡在「全自动」下会被直接开始，等于替玩家选了）。模型没说话时补一句，下一轮的对话历史里才知道问过
			msg := strings.TrimSpace(m.Content)
			if msg == "" {
				msg = askUpgradeSay
			}
			return Reply{Text: msg, Cards: withoutInfo(cards, text)}, nil
		}
		if len(pendings) > 0 {
			cards = withoutInfo(cards, text)
			msg := strings.TrimSpace(m.Content)
			if msg == "" {
				msg = "请确认以下操作："
			}
			return Reply{Text: msg, Cards: cards}, nil
		}
	}
	return Reply{Text: "调用步数已达上限，未完成该请求。请简化指令后重试。", Cards: cards}, nil
}

// askUpgradeSay 是出了支援卡升级问卡、模型又没说话时这一轮的那句话。
const askUpgradeSay = "编成方案里有支援卡还没升满：升不升级请在下面的卡上选。"

// confirmNudge：模型没调工具却说「请确认以下操作」时补的一句（N152）。
const confirmNudge = "（系统提示：你上一条回复没有调用工具，所以不会出现确认卡。要开局 / 发起任务，请调用 run_start 等工具；不需要确认就直接回答。）"

// hasConfirmCard：这一轮已经出过确认卡（资料卡不算：先查库存再开局时，前面会先有资料卡，CodeRabbit #325）。
func hasConfirmCard(cards []map[string]any) bool {
	for _, c := range cards {
		if c["type"] == "confirm" {
			return true
		}
	}
	return false
}

// mimicsConfirm：回复只是「请确认以下操作」「要开始「…」吗？点下面的确认卡。」这类等卡的话（照抄历史，N152）。
func mimicsConfirm(text string) bool {
	t := strings.TrimSpace(text)
	return t != "" && (strings.HasPrefix(t, "请确认以下操作") || strings.Contains(t, "点下面的确认卡"))
}

// withoutInfo 去掉这一轮的资料卡（info_* 查询结果）：这一轮要出选偶像卡或开局确认卡时，查偶像卡只是为了拿编号，
// 卡片跟着确认卡一起出来就是刷屏（N64，G1 第 5 轮 11-27：说「回忆编成可以覆盖13号」，确认卡上方挂了 74 条偶像卡）。
// 玩家单纯问资料（没有确认卡、选择卡）时照常给；这句话里明确说了要看（「看看」「有哪些」「列一下」）也照常给（#194 review）。
func withoutInfo(cards []map[string]any, said string) []map[string]any {
	for _, w := range []string{"看", "哪些", "列", "资料", "有什么"} {
		if strings.Contains(said, w) {
			return cards
		}
	}
	out := cards[:0:0]
	for _, c := range cards {
		if c["type"] != "info" {
			out = append(out, c)
		}
	}
	return out
}

// choose_idol：让玩家在几张偶像卡里点选（11-25 review：原来是文字列表，玩家只能打字回答）。不经 hiro 命令行，
// 只在对话里出一张选择卡；玩家点了，界面以玩家身份回一句「用【卡名】」（不给玩家看编号），模型下一轮按卡名查编号再开局。
const chooseIdolTool = "choose_idol"

var chooseIdolDef = toolDef{Type: "function", Function: toolDefFunc{Name: chooseIdolTool,
	Description: "有几张偶像卡都合适、要玩家挑一张时用：界面给玩家一张能点的选择卡（卡面 + 卡名），玩家点了会回你一句。调用后这一轮就结束，等玩家选。",
	Parameters: map[string]any{"type": "object", "required": []string{"idols"}, "properties": map[string]any{
		"question": map[string]any{"type": "string", "description": "卡片上方的一句问话，例：要用哪张琴音？"},
		"idols":    map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "候选偶像卡编号（info_idols 里的 id），2～8 张"},
	}}}}

// chooseIdolCard 把 choose_idol 的参数做成选择卡；候选的卡名、稀有度、流派从这一轮查过的偶像卡里补上（没查过的界面自己按编号查）。
func chooseIdolCard(arguments string, cards []map[string]any) (map[string]any, string) {
	var in struct {
		Question string   `json:"question"`
		Idols    []string `json:"idols"`
	}
	if json.Unmarshal([]byte(arguments), &in) != nil || len(in.Idols) == 0 {
		return nil, `{"ok":false,"error":{"code":"bad_args","message":"idols 要给偶像卡编号列表"}}`
	}
	if len(in.Idols) > 8 {
		in.Idols = in.Idols[:8]
	}
	known := map[string]map[string]any{}
	for _, c := range cards {
		if c["type"] != "info" || c["kind"] != "idols" {
			continue
		}
		items, _ := c["items"].([]map[string]any)
		for _, it := range items {
			if id, _ := it["id"].(string); id != "" {
				known[id] = it
			}
		}
	}
	opts := make([]any, 0, len(in.Idols))
	for _, id := range in.Idols {
		if it := known[id]; it != nil {
			opts = append(opts, it)
		} else {
			opts = append(opts, map[string]any{"id": id})
		}
	}
	return map[string]any{"type": "choice", "kind": "idols", "question": in.Question, "options": opts, "status": "waiting"},
		`{"ok":true,"data":{"message":"已经给玩家出了选择卡，等玩家点选；这一轮到此为止"}}`
}

// ExtTool 是外部插件的一个工具。
type ExtTool struct {
	Spec ToolSpec
	Run  func(ctx context.Context, args map[string]any) Result
}

// upgradeAskSummary 是开局检查问「要不要升级支援卡」（support_upgrade_ask）时的工具行：在等玩家在问卡上选，不算失败（N278 PR 6）。
const upgradeAskSummary = "等你选是否升级支援卡"

// toolSummary 把工具结果缩成一句给人看的话。
func toolSummary(r *Result, content string, pending *Pending) string {
	if pending != nil {
		return "待确认"
	}
	if r == nil {
		var e struct {
			Error *CliError `json:"error"`
		}
		if json.Unmarshal([]byte(content), &e) == nil && e.Error != nil {
			return errSummary(e.Error)
		}
		return ""
	}
	if !r.OK {
		if r.Error != nil {
			return errSummary(r.Error)
		}
		return "失败"
	}
	var d struct {
		Items []json.RawMessage `json:"items"`
	}
	if json.Unmarshal(r.Data, &d) == nil && d.Items != nil {
		return fmt.Sprintf("%d 条", len(d.Items))
	}
	return "完成"
}

// errSummary 是出错结果的工具行：问要不要升级支援卡是在等玩家选、不是失败；别的写「失败：原话」。
func errSummary(e *CliError) string {
	if e.Code == shell.SupportUpgradeAsk {
		return upgradeAskSummary
	}
	return "失败：" + e.Message
}

// runExt 跑外部插件的工具：参数原样交给插件，结果截断后交回模型。
func (a *Agent) runExt(ctx context.Context, t ExtTool, arguments string) string {
	var args map[string]any
	if strings.TrimSpace(arguments) != "" {
		if err := json.Unmarshal([]byte(arguments), &args); err != nil {
			return `{"ok":false,"error":{"code":"bad_args","message":"参数不是 JSON"}}`
		}
	}
	r := t.Run(ctx, args)
	a.last = &r
	b, _ := json.Marshal(r)
	content := string(b)
	if len(content) > maxToolResult {
		content = content[:maxToolResult] + "…（太长，截断了）"
	}
	return content
}

func (a *Agent) runTool(ctx context.Context, byName map[string]ToolSpec, c toolCall) (string, map[string]any, *Pending) {
	t, ok := byName[c.Function.Name]
	if !ok {
		return `{"ok":false,"error":{"code":"not_allowed","message":"没有这个工具，或者它只能由玩家在界面上操作"}}`, nil, nil
	}
	argv, err := toolArgv(t, c.Function.Arguments)
	if err != nil {
		b, _ := json.Marshal(map[string]any{"ok": false, "error": map[string]string{"code": "bad_args", "message": err.Error()}})
		return string(b), nil, nil
	}
	r := a.Hiro.Call(ctx, argv)
	a.last = &r
	b, _ := json.Marshal(r)
	content := string(b)
	if len(content) > maxToolResult {
		content = content[:maxToolResult] + "…（太长，截断了；用筛选参数缩小范围）"
	}
	switch {
	case r.Pending != nil:
		return content, map[string]any{"type": "confirm", "pending": r.Pending, "status": "waiting"}, r.Pending
	case !r.OK && r.Error != nil && (r.Error.Code == "hiro_missing" || r.Error.Code == "bad_output" || r.Error.Code == "service_down"):
		return content, map[string]any{"type": "error", "error": r.Error}, nil
	case !r.OK && r.Error != nil && r.Error.Code == shell.SupportUpgradeAsk:
		// N278：开局要问升不升级支援卡：出问卡让玩家点（不替玩家选）；data 不全（旧 CLI）时只把结果交给模型
		if card, ok := shell.AskCard(r.Error); ok {
			return content, card, nil
		}
	case r.OK && (t.Name == "plan formation" || t.Name == "plan show"):
		var plan map[string]any
		if json.Unmarshal(r.Data, &plan) == nil {
			delete(plan, "report") // 编成卡只要结构；全文在交给模型的结果里
			return content, map[string]any{"type": "formation", "plan": plan}, nil
		}
	case r.OK && t.Name == "report bundle": // 设计 2026-12-04：错误信息整理好了，cockpit 插件画成卡（去 GitHub 提交 / 复制）
		var data map[string]any
		if json.Unmarshal(r.Data, &data) == nil {
			return content, map[string]any{"type": "issue-report", "data": data}, nil
		}
	case r.OK && strings.HasPrefix(t.Name, "usage "):
		var data map[string]any
		if json.Unmarshal(r.Data, &data) == nil {
			return content, map[string]any{"type": "usage-table", "tool": t.Name, "data": data}, nil // 用量插件画
		}
	case r.OK && infoTitles[t.Name] != "":
		var d struct {
			Items     []map[string]any `json:"items"`
			ScannedAt *string          `json:"scanned_at"`
			Hint      string           `json:"hint"`
			Slices    map[string]any   `json:"slices"` // 回忆的片覆盖（设计 5.8）
		}
		if json.Unmarshal(r.Data, &d) == nil && len(d.Items) > 0 {
			card := map[string]any{"type": "info", "title": infoTitles[t.Name], "kind": strings.ReplaceAll(strings.TrimPrefix(t.Name, "info "), "-", "_"),
				"items": d.Items, "scannedAt": d.ScannedAt, "hint": d.Hint}
			if d.Slices != nil {
				card["slices"] = d.Slices
			}
			return content, card, nil
		}
	}
	return content, nil, nil
}

// ---------------------------------------------------------------------------- OpenAI 兼容接口（DeepSeek）

// OpenAICompat 是 OpenAI 兼容的 chat completions 接口（DeepSeek、OpenAI）。
type OpenAICompat struct {
	BaseURL string // 例如 https://api.deepseek.com
	Model   string
	Key     string
	Client  *http.Client
	// Home 是 HIRO_HOME（记流水账用，空则不记）；Provider 是服务商 id（空则由 BaseURL 反推）
	Home     string
	Provider string
}

// openAIUsage 是 OpenAI 兼容接口返回的 usage（DeepSeek 另有 prompt_cache_hit_tokens）。
type openAIUsage struct {
	Prompt     *int `json:"prompt_tokens"`
	Completion *int `json:"completion_tokens"`
	Details    *struct {
		Cached *int `json:"cached_tokens"`
	} `json:"prompt_tokens_details"`
	CacheHit *int `json:"prompt_cache_hit_tokens"`
}

// record 记一行（失败只写日志）：prompt_tokens 含缓存命中部分，拆开记，避免重复计价（同 Python _openai_usage）。
func (o OpenAICompat) record(ctx context.Context, u *openAIUsage, ok bool) {
	if o.Home == "" {
		return
	}
	prov := o.Provider
	if prov == "" || prov == "custom" {
		prov = usagelog.ProviderOf(o.BaseURL)
	}
	row := usagelog.Row{Source: "chat", Thread: usagelog.ThreadOf(ctx), Provider: prov, Model: o.Model, OK: ok}
	if u != nil {
		var cached *int
		if u.Details != nil && u.Details.Cached != nil {
			cached = u.Details.Cached
		} else if u.CacheHit != nil {
			cached = u.CacheHit
		}
		row.Input, row.Output, row.CacheRead = u.Prompt, u.Completion, cached
		if u.Prompt != nil && cached != nil {
			in := *u.Prompt - *cached
			row.Input = &in
		}
	}
	if err := usagelog.Record(o.Home, row); err != nil {
		log.Printf("用量记不进流水账：%v", err)
	}
}

// ErrUnauthorized 是 Key 不对。
var ErrUnauthorized = &plugin.UserError{
	Message: "模型 API Key 无效或已过期",
	Hint:    "请前往「设置 → AI 模型」更新 API Key 后重试。",
	Actions: []string{plugin.ActionSettings},
}

// modelError 是模型服务出错时给玩家看的话：断网、余额不足、服务商出错都能「再试一次」。
func modelError(msg, hint string, err error, actions ...string) error {
	if len(actions) == 0 {
		actions = []string{plugin.ActionRetry}
	}
	return &plugin.UserError{Message: msg, Hint: hint, Actions: actions, Err: err}
}

func (o OpenAICompat) Chat(ctx context.Context, messages []chatMessage, tools []toolDef) (chatMessage, error) {
	body := map[string]any{"model": o.Model, "messages": messages}
	if len(tools) > 0 {
		body["tools"] = tools
	}
	b, _ := json.Marshal(body)
	req, err := http.NewRequestWithContext(ctx, "POST", strings.TrimRight(o.BaseURL, "/")+"/chat/completions", bytes.NewReader(b))
	if err != nil {
		return chatMessage{}, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+o.Key)
	client := o.Client
	if client == nil {
		client = &http.Client{Timeout: 120 * time.Second}
	}
	resp, err := client.Do(req)
	if err != nil {
		o.record(ctx, nil, false)
		if ctx.Err() != nil {
			return chatMessage{}, err // 玩家自己取消 / 程序退出：不当成网络问题
		}
		// G1 §8 错误文案：原来把 Go 的原始报错（dial tcp: lookup …: no such host）直接给玩家
		return chatMessage{}, modelError("无法连接模型服务（网络异常或服务不可用）", "请检查网络后点击「重试」。", err)
	}
	defer resp.Body.Close()
	raw, rerr := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if rerr != nil {
		o.record(ctx, nil, false)
		if ctx.Err() != nil {
			return chatMessage{}, rerr // 读到一半玩家取消了：保留取消错误，不说「回答看不懂」（#129 review）
		}
		return chatMessage{}, modelError("模型响应中断", "请检查网络后点击「重试」。", rerr)
	}
	var out struct {
		Choices []struct {
			Message chatMessage `json:"message"`
		} `json:"choices"`
		Usage *openAIUsage `json:"usage"`
	}
	jerr := json.Unmarshal(raw, &out)
	o.record(ctx, out.Usage, resp.StatusCode < 300 && jerr == nil && len(out.Choices) > 0)
	switch {
	case resp.StatusCode == 401 || resp.StatusCode == 403:
		return chatMessage{}, ErrUnauthorized
	case resp.StatusCode == 402:
		return chatMessage{}, modelError("模型账户余额不足", "请充值后重试，或前往「设置 → AI 模型」切换其他模型。",
			errors.New("HTTP 402"), plugin.ActionRetry, plugin.ActionSettings)
	case resp.StatusCode >= 300:
		msg := string(raw)
		if len(msg) > 300 {
			msg = msg[:300]
		}
		return chatMessage{}, modelError(fmt.Sprintf("模型服务返回异常（HTTP %d）", resp.StatusCode), "通常为服务商临时故障，请稍后重试。",
			fmt.Errorf("HTTP %d：%s", resp.StatusCode, msg))
	}
	if jerr != nil || len(out.Choices) == 0 {
		return chatMessage{}, modelError("模型返回格式异常", "请检查模型名称是否正确，或稍后重试。",
			jerr, plugin.ActionRetry, plugin.ActionSettings)
	}
	return out.Choices[0].Message, nil
}

// LoadTools 从工具层取命令列表（hiro tools）。
func LoadTools(ctx context.Context, h *Hiro) ([]ToolSpec, error) {
	r := h.Call(ctx, []string{"tools"})
	if !r.OK {
		if r.Error != nil {
			return nil, errors.New(r.Error.Message)
		}
		return nil, errors.New("取不到工具列表")
	}
	var d struct {
		Tools []ToolSpec `json:"tools"`
	}
	if err := json.Unmarshal(r.Data, &d); err != nil {
		return nil, err
	}
	sort.SliceStable(d.Tools, func(i, j int) bool { return d.Tools[i].Name < d.Tools[j].Name })
	return d.Tools, nil
}

// ---------------------------------------------------------------------------- 图片（设计 2026-12-04「看截图」）

// frameMaxBytes：job frame 已经把画面压到 ≤150 KB，这里再兜一道，太大的不发。
const frameMaxBytes = 400_000

// framePath 是 job_frame 结果里的图片路径；失败或没有时为空。
func framePath(r *Result) string {
	if r == nil || !r.OK {
		return ""
	}
	var d struct {
		Path string `json:"path"`
	}
	_ = json.Unmarshal(r.Data, &d)
	return d.Path
}

// frameMessage 把这一步 job_frame 取到的画面做成一条带图的 user 消息；关了附图、模型不收图、读不到图时为 nil。
func (a *Agent) frameMessage(paths []string) *chatMessage {
	if a.ImagesOff || a.noImage() {
		return nil
	}
	var urls []string
	for _, p := range paths {
		if p == "" {
			continue
		}
		b, err := os.ReadFile(p)
		if err != nil || len(b) == 0 || len(b) > frameMaxBytes {
			continue
		}
		urls = append(urls, "data:image/jpeg;base64,"+base64.StdEncoding.EncodeToString(b))
	}
	if len(urls) == 0 {
		return nil
	}
	return &chatMessage{Role: "user", Content: "（上面 job_frame 取到的游戏画面）", Images: urls}
}

func hasImages(msgs []chatMessage) bool {
	for _, m := range msgs {
		if len(m.Images) > 0 {
			return true
		}
	}
	return false
}

func withoutImages(msgs []chatMessage) []chatMessage {
	out := make([]chatMessage, 0, len(msgs))
	for _, m := range msgs {
		if len(m.Images) > 0 {
			m.Images = nil
			m.Content += "（模型不支持看图，画面已省略：参考 job_show 里的事件和判页结果）"
		}
		out = append(out, m)
	}
	return out
}

// rejectsImages：服务商因为消息里有图而拒绝（各家报错写法不同，按关键词认；只在请求真带了图时才用来判断）。
func rejectsImages(err error) bool {
	var ue *plugin.UserError
	text := err.Error()
	if errors.As(err, &ue) && ue.Err != nil {
		text += " " + ue.Err.Error()
	}
	text = strings.ToLower(text)
	if strings.Contains(text, "http 404") {
		// OpenRouter 等不收图时可能回 404（终审 I3）；404 只认明确说图片输入的，模型名里的 vision 不算（CodeRabbit #373 第二轮）
		for _, k := range []string{"image input", "support image", "image_url", "images are not supported"} {
			if strings.Contains(text, k) {
				return true
			}
		}
		return false
	}
	if !strings.Contains(text, "http 400") && !strings.Contains(text, "http 422") && !strings.Contains(text, "http 415") {
		return false
	}
	for _, k := range []string{"image", "vision", "multimodal", "multi-modal", "content type", "unknown variant"} {
		if strings.Contains(text, k) {
			return true
		}
	}
	return false
}

type modelKeyer interface{ modelKey() string }

// modelKey：地址也算（自定义服务商换地址要重试，CodeRabbit #373），但去掉地址里的账号密码，记录文件里不留凭据。
func (o OpenAICompat) modelKey() string {
	return urlUserinfo.ReplaceAllString(o.BaseURL, "$1") + "|" + o.Provider + ":" + o.Model
}

var urlUserinfo = regexp.MustCompile(`(?i)^([a-z][a-z0-9+.-]*://)[^/?#\s]*@`)

var noImageMem sync.Map // Home 为空时只在进程里记

func (a *Agent) noImageKey() string {
	if k, ok := a.Provider.(modelKeyer); ok {
		return k.modelKey()
	}
	return ""
}

func (a *Agent) noImagePath() string {
	if a.Home == "" {
		return ""
	}
	return filepath.Join(a.Home, "agent", "no-image-models.json")
}

func (a *Agent) noImage() bool {
	key := a.noImageKey()
	if key == "" {
		return false
	}
	if p := a.noImagePath(); p != "" {
		var list []string
		if b, err := os.ReadFile(p); err == nil && json.Unmarshal(b, &list) == nil {
			for _, k := range list {
				if k == key {
					return true
				}
			}
		}
		return false
	}
	_, ok := noImageMem.Load(key)
	return ok
}

func (a *Agent) markNoImage() {
	key := a.noImageKey()
	if key == "" || a.noImage() {
		return
	}
	p := a.noImagePath()
	if p == "" {
		noImageMem.Store(key, true)
		return
	}
	var list []string
	if b, err := os.ReadFile(p); err == nil {
		_ = json.Unmarshal(b, &list)
	}
	list = append(list, key)
	b, _ := json.MarshalIndent(list, "", "  ")
	_ = os.MkdirAll(filepath.Dir(p), 0o755)
	_ = os.WriteFile(p, b, 0o600) // 和 settings.json 一样只给本人读
}
