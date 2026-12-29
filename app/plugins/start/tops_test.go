package start

import (
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"
	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func TestTopsStart(t *testing.T) {
	for _, tc := range []struct {
		name    string
		w, h    int
		actions []string
		want    string
	}{
		{"single", 410, 490, nil, "run start tops --max-runs 1 --tops-route Sense"},
		{"routes", 410, 490, []string{"Logic"}, "run start tops --max-runs 1 --tops-route Logic"},
		{"compact", 410, 490, nil, "run start tops --max-runs 1"},
		{"resume", 410, 490, []string{"继续上局"}, "run start tops --max-runs 1 --command resume"},
		{"takeover", 410, 490, []string{"接管当前局", "Logic"}, "run start tops --max-runs 1 --tops-route Logic --tops-takeover"},
		{"wide", 900, 640, []string{"3 局", "允许免费重试和使用再挑战券"}, "run start tops --max-runs 3 --tops-retry"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h, p := host(), New()
			if tc.name == "single" || tc.name == "routes" || tc.name == "resume" || tc.name == "takeover" {
				routes := `{"routes":["Sense","Logic","Anomaly"]}`
				if tc.name == "single" {
					routes = `{"routes":["Sense"]}`
				}
				h.Resp["run tops-routes"] = plugintest.New(map[string]string{"run tops-routes": routes}).Resp["run tops-routes"]
			}
			tt := ui.NewTester(plugintest.PageView(p, h, ""), tc.w, tc.h)
			for _, action := range append([]string{"TOPS"}, tc.actions...) {
				if err := tt.Click(action); err != nil {
					t.Fatalf("%v %q", err, tt.Texts())
				}
				tt.Frame()
			}
			if out := os.Getenv("HIRO_PREVIEW_OUT"); out != "" {
				f, err := os.Create(filepath.Join(out, "tops-"+tc.name+".png"))
				if err != nil {
					t.Fatal(err)
				}
				defer f.Close()
				if err = png.Encode(f, tt.Image()); err != nil {
					t.Fatal(err)
				}
			}
			if err := tt.Click("开始"); err != nil {
				t.Fatal(err)
			}
			if len(h.RunArgs_) != 1 || strings.Join(h.RunArgs_[0][1:], " ") != tc.want {
				t.Fatalf("%v", h.RunArgs_)
			}
			e, ok := p.Explain(h, hiroapi.Pending{Command: tc.want})
			if !ok || !strings.Contains(e.Title, "TOPS") || strings.Contains(e.Subtitle, "回忆编成") == (tc.name == "resume" || tc.name == "takeover") || strings.Contains(e.Cost, "再挑战券") != (tc.name == "wide") {
				t.Fatalf("%+v", e)
			}
			h.Live = "busy"
			tt.Frame()
			_ = tt.Click("开始")
			if len(h.RunArgs_) != 1 {
				t.Fatal("有任务时不能重复启动")
			}
		})
	}
}
