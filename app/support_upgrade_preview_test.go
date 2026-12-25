package main

import (
	"context"
	"encoding/json"
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
)

// N278：支援卡升级问卡的离屏预览（对话里、页面弹框，宽 / 窄两档）。设了 HIRO_PREVIEW_OUT 才画，PNG 不进仓库。
// 例：HIRO_PREVIEW_OUT=.preview go test -run TestPreviewSupportUpgradeAsk .
func TestPreviewSupportUpgradeAsk(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	askErr := `{"code":"support_upgrade_ask","message":"发现了更好的支援卡，是否将支援卡升级？","hint":"h","data":{"items":[` +
		`{"support_card_id":"s_card-3-0070","name":"光に向かって","rarity":"SSR","level_now":1,"level_target":60,"pt":207700},` +
		`{"support_card_id":"s_card-2-0001","name":"一緒に行こう！","rarity":"SR","level_now":20,"level_target":40,"pt":19840},` +
		`{"support_card_id":"s_card-1-0009","name":"はじめの一歩","rarity":"R","level_now":1,"level_target":20,"pt":null}],` +
		`"pt_total":null,"pt_have":null,"args":["hajime","--idol","i_card-skin-ttmr-3-0012"]}}`
	call := func(_ context.Context, args []string) hiroapi.Result {
		key := strings.Join(args, " ")
		switch {
		case strings.HasPrefix(key, "run start hajime"):
			var e hiroapi.CliError
			_ = json.Unmarshal([]byte(askErr), &e)
			return hiroapi.Result{Exit: 1, Error: &e}
		case strings.HasPrefix(key, "catalog lookup"):
			return hiroapi.Result{OK: true, Data: json.RawMessage(`{"items":{"s_card-3-0070":{"kind":"supports","name":"迎向光芒","rarity":"SSR"}}}`)}
		case key == "run status":
			return hiroapi.Result{OK: true, Data: json.RawMessage(`{"current":null,"recent":[]}`)}
		}
		return hiroapi.Result{OK: true, Data: json.RawMessage(`{}`)}
	}
	for _, size := range [][2]int{{1280, 800}, {960, 640}} {
		home := t.TempDir()
		a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
		_ = a.Save(Settings{Provider: "deepseek", Model: "deepseek-flash", WizardDone: true, OpenIn: "chat"}, "sk-preview-not-real")
		run := &shell.SyncRunner{}
		app := buildApp(appDeps{Home: home, Call: call, Assistant: a, Bootstrap: &Bootstrap{Home: home, Hiro: &Hiro{}}, Run: run,
			Ready: func(context.Context) bool { return true }})
		tt := ui.NewTester(app.View, size[0], size[1])
		tt.SetScale(2)
		settle := func() {
			for i := 0; i < 8; i++ {
				tt.Frame()
				if run.Drain() == 0 {
					break
				}
			}
			tt.Frame()
		}
		save := func(name string) {
			_ = os.MkdirAll(out, 0o755)
			f, err := os.Create(filepath.Join(out, name+".png"))
			if err != nil {
				t.Fatal(err)
			}
			defer f.Close()
			if err := png.Encode(f, tt.Image()); err != nil {
				t.Fatal(err)
			}
		}
		suffix := "-" + map[int]string{1280: "wide", 960: "narrow"}[size[0]]
		settle()
		app.SetMode(shell.ModeChat)
		app.NewThread()
		var e hiroapi.CliError
		_ = json.Unmarshal([]byte(askErr), &e)
		card, _ := shell.AskCard(&e)
		app.Current().Messages = append(app.Current().Messages,
			&shell.Message{ID: "m1", Role: "user", Text: "帮我用月村手毬打一把初"},
			&shell.Message{ID: "m2", Role: "agent", Text: "编成方案里有支援卡还没升满：升不升级请在下面的卡上选。", Cards: []map[string]any{card}})
		settle()
		save("upgrade-ask-chat" + suffix)
		card["status"], card["picked"] = "picked", "no"
		settle()
		save("upgrade-ask-chat-picked" + suffix)
		app.SetMode(shell.ModePages)
		settle()
		app.RunArgs("开局", []string{"run", "start", "hajime", "--idol", "i_card-skin-ttmr-3-0012"})
		settle()
		save("upgrade-ask-pages" + suffix)
	}
}
