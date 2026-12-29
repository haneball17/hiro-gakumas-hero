package shell

import (
	"encoding/json"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// CardsFor 把一条命令的结果做成卡片：待确认 → 确认卡；开局要问升不升级支援卡 → 问卡；失败 → 出错卡；开了任务 → 对局卡；有 items → 信息卡。
func CardsFor(r hiroapi.Result) []plugin.Card {
	if !r.OK {
		e := r.Error
		if e == nil {
			e = &hiroapi.CliError{Code: "error", Message: "运行出错"}
		}
		if card, ok := AskCard(e); ok {
			return []plugin.Card{card}
		}
		return []plugin.Card{{"type": "error", "error": map[string]any{"code": e.Code, "message": e.Message, "hint": e.Hint}}}
	}
	if r.Pending != nil {
		return []plugin.Card{ConfirmCard(*r.Pending)}
	}
	var d map[string]any
	_ = json.Unmarshal(r.Data, &d)
	if job, ok := d["job"].(map[string]any); ok {
		if id, _ := job["id"].(string); id != "" {
			return []plugin.Card{{"type": "run", "jobId": id}}
		}
	}
	if items, ok := d["items"].([]any); ok {
		kind, _ := d["kind"].(string)
		return []plugin.Card{{"type": "info", "title": "", "kind": kind, "items": items, "scannedAt": d["scanned_at"], "hint": d["hint"]}}
	}
	return []plugin.Card{}
}

// SupportUpgradeAsk 是开局检查发现方案里有支援卡没升到能升的等级、要玩家定升不升级时的错误码（N278，CLI 的 _check_formation_plan）。
const SupportUpgradeAsk = "support_upgrade_ask"

// AskCard 把「要不要升级支援卡」的错误做成问卡（type support_upgrade，开局插件画）：卡上带要升级的卡（items）、合计 / 持有 Pt
// 和重发用的开局参数（args，不含 run start）。不是这个错误、没带 data（旧 CLI）、data 读不出或没有重发参数时 ok=false，照旧出出错卡。
// 问卡不是待确认：权限档（perm.go Allows）管不到它，「全自动」也停下等玩家点。
func AskCard(e *hiroapi.CliError) (plugin.Card, bool) {
	if e == nil || e.Code != SupportUpgradeAsk || len(e.Data) == 0 {
		return nil, false
	}
	var d map[string]any
	if json.Unmarshal(e.Data, &d) != nil || d == nil {
		return nil, false
	}
	args, _ := d["args"].([]any)
	if len(args) == 0 {
		return nil, false
	}
	card := plugin.Card{"type": "support_upgrade", "status": "waiting", "message": e.Message,
		"items": d["items"], "pt_total": d["pt_total"], "pt_have": d["pt_have"], "args": args}
	// 这台设备还不能自动升级（N278 PR 6）：CLI 照样问，带 upgrade_supported=false 和原因；旧 CLI 没这两个键 = 能升级
	for _, k := range []string{"upgrade_supported", "upgrade_reason"} {
		if v, ok := d[k]; ok {
			card[k] = v
		}
	}
	return card, true
}

// ConfirmCard 是一张等确认的卡。
func ConfirmCard(p hiroapi.Pending) plugin.Card {
	return plugin.Card{"type": "confirm", "status": "waiting",
		"pending": p.Map()}
}
