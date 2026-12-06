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

// 首页和「开始培育」「领日常奖励」弹窗的离屏预览（设计 docs/ryugi/specs/2026-11-30-home-start-daily-design.md）：设了 HIRO_PREVIEW_OUT 才画。
// 卡面图放 HIRO_PREVIEW_ASSETS/<asset>.webp|png（游戏图不进仓库）。
//
//	HIRO_PREVIEW_OUT=.preview HIRO_PREVIEW_ASSETS=<目录> go test -run TestPreviewHome .
func TestPreviewHome(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	assets := os.Getenv("HIRO_PREVIEW_ASSETS")
	sprite := func(asset string) string {
		for _, ext := range []string{".webp", ".png", ".jpg"} {
			if p := filepath.Join(assets, asset+ext); assets != "" && exists(p) {
				return p
			}
		}
		return ""
	}
	resp := func(args []string) string {
		key := strings.Join(args, " ")
		switch {
		case strings.HasPrefix(key, "catalog lookup"):
			return `{"items":{"i_card-skin-fktn-3-0001":{"kind":"idols","name":"【学園生活】藤田ことね","rarity":"SSR","asset":"fktn","attr":"Da"},"i_card-skin-ttmr-3-0012":{"kind":"idols","name":"【Luna say maybe】月村手毬","rarity":"SSR","asset":"ttmr","attr":"Vo"}}}`
		case strings.HasPrefix(key, "catalog sprite"):
			b, _ := json.Marshal(map[string]string{"path": sprite(args[2])})
			return string(b)
		case key == "run status":
			return `{"current":null,"recent":[{"id":"j5","kind":"hajime","state":"done","summary":"初","started_at":1795900000,"params":{"idol":"i_card-skin-fktn-3-0001","difficulty":"regular"}},` +
				`{"id":"j4","kind":"nia","state":"done","summary":"N.I.A","started_at":1795800000,"params":{"idol":"i_card-skin-ttmr-3-0012","difficulty":"pro"}}]}`
		case key == "info summary":
			return `{"account":{"plv":65,"ap":87,"ap_max":100},"kinds":{}}`
		case strings.HasPrefix(key, "usage monthly"):
			return `{"rows":[{"key":"2026-11","calls":3,"total":1200,"cost":{"CNY":0.00015}}],"totals":{"calls":3,"total":1200,"cost":{"CNY":0.00015}}}`
		case strings.HasPrefix(key, "doctor"):
			return `{"items":[{"id":"platform","ok":true,"detail":"Mac · PlayCover：已连上"}]}`
		}
		return `{}`
	}
	home := t.TempDir()
	a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
	_ = a.Save(Settings{Provider: "deepseek", Model: "deepseek-flash", WizardDone: true}, "sk-preview-not-real")
	run := &shell.SyncRunner{}
	app := buildApp(appDeps{Home: home, Call: func(_ context.Context, args []string) hiroapi.Result {
		return hiroapi.Result{OK: true, Data: json.RawMessage(resp(args))}
	}, Assistant: a, Bootstrap: &Bootstrap{Home: home, Hiro: &Hiro{}}, Run: run, Ready: func(context.Context) bool { return true }})
	tt := ui.NewTester(app.View, 1280, 800)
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
	for i := 0; i < 3; i++ {
		settle()
	}
	save("home-1")
	if err := tt.Click("开始培育"); err != nil {
		t.Fatal(err)
	}
	settle()
	save("home-2-produce")
	if err := tt.Click("取消"); err != nil {
		t.Fatal(err)
	}
	settle()
	if err := tt.Click("领日常奖励"); err != nil {
		t.Fatal(err)
	}
	settle()
	_ = tt.Click("硬币扭蛋")
	settle()
	save("home-3-daily")
}
