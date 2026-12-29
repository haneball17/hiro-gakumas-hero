package shell

import (
	"encoding/json"
	"testing"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
)

// askData 是 run start 发现方案里有支援卡没升满时 CLI 带回来的 error.data（N278 PR 3 / PR 4 的约定）。
const askData = `{"items":[{"support_card_id":"s_card-3-0070","name":"光に向かって","rarity":"SSR","level_now":1,"level_target":60,"pt":207700},` +
	`{"support_card_id":"s_card-2-0001","name":null,"rarity":"SR","level_now":20,"level_target":40,"pt":null}],` +
	`"pt_total":null,"pt_have":null,"args":["hajime","--idol","i_card-skin-ttmr-3-0012","--difficulty","pro"]}`

func askResult() hiroapi.Result {
	return hiroapi.Result{Exit: 1, Error: &hiroapi.CliError{Code: "support_upgrade_ask", Message: "发现了更好的支援卡，是否将支援卡升级？",
		Hint: "带 --support-upgrade yes|no 重新开局", Data: json.RawMessage(askData)}}
}

// N278：开局检查问「要不要升级支援卡」时出问卡（不是出错卡），卡上带要升级的卡和重发用的参数。
func TestCardsForSupportUpgradeAsk(t *testing.T) {
	cards := CardsFor(askResult())
	if len(cards) != 1 {
		t.Fatalf("卡片 %+v", cards)
	}
	c := cards[0]
	if c["type"] != "support_upgrade" || c["status"] != "waiting" || c["message"] != "发现了更好的支援卡，是否将支援卡升级？" {
		t.Errorf("问卡 %+v", c)
	}
	items, _ := c["items"].([]any)
	args, _ := c["args"].([]any)
	if len(items) != 2 || len(args) != 5 || args[0] != "hajime" {
		t.Errorf("问卡没带上卡和参数：items=%v args=%v", items, args)
	}
	if _, ok := c["pt_total"]; !ok {
		t.Errorf("合计 Pt 的键没带上（null 也要带）：%+v", c)
	}
}

// 没带 data（旧 CLI）、data 读不出、或没有重发参数时，照旧出普通出错卡；别的错误码带了 data 也照旧。
func TestCardsForSupportUpgradeAskWithoutDataIsError(t *testing.T) {
	for name, e := range map[string]*hiroapi.CliError{
		"无 data":  {Code: "support_upgrade_ask", Message: "发现了更好的支援卡，是否将支援卡升级？"},
		"data 坏了": {Code: "support_upgrade_ask", Message: "m", Data: json.RawMessage(`[1,2]`)},
		"无参数":     {Code: "support_upgrade_ask", Message: "m", Data: json.RawMessage(`{"items":[],"args":[]}`)},
		"别的错误码":   {Code: "busy", Message: "已经有任务在跑", Data: json.RawMessage(askData)},
	} {
		cards := CardsFor(hiroapi.Result{Exit: 1, Error: e})
		if len(cards) != 1 || cards[0]["type"] != "error" {
			t.Errorf("%s：应是出错卡 %+v", name, cards)
		}
	}
}

// N278 PR 6：这台设备还不能自动升级时 CLI 照样问，data 带 upgrade_supported=false 和原因，问卡原样带上；旧 CLI 没这两个键时不加（缺 = 能升级）。
func TestCardsForSupportUpgradeAskUnsupportedDevice(t *testing.T) {
	r := askResult()
	r.Error.Data = json.RawMessage(askData[:len(askData)-1] + `,"upgrade_supported":false,"upgrade_reason":"这台设备还不能自动升级支援卡"}`)
	c := CardsFor(r)[0]
	if c["type"] != "support_upgrade" || c["upgrade_supported"] != false || c["upgrade_reason"] != "这台设备还不能自动升级支援卡" {
		t.Errorf("问卡没带上设备支不支持：%+v", c)
	}
	old := CardsFor(askResult())[0]
	if _, ok := old["upgrade_supported"]; ok {
		t.Errorf("旧 CLI 没给 upgrade_supported，问卡不该自己加：%+v", old)
	}
	if _, ok := old["upgrade_reason"]; ok {
		t.Errorf("旧 CLI 没给 upgrade_reason，问卡不该自己加：%+v", old)
	}
}
