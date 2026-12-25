package cockpit

import (
	"encoding/json"
	"image"
	"image/color"
	"image/png"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func TestPreviewPointExcludesLandscapeBars(t *testing.T) {
	x, y, ok := previewPoint(150, 266.6667, 300, 533.3334, 1280, 720)
	if !ok || x < .499 || x > .501 || y < .499 || y > .501 {
		t.Fatalf("center: %v %v %v", x, y, ok)
	}
	if _, _, ok := previewPoint(150, 20, 300, 533.3334, 1280, 720); ok {
		t.Fatal("letterbox accepted as input")
	}
}

func TestPreviewClickOnlyWhileTakenOver(t *testing.T) {
	inputs := make(chan map[string]any, 2)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/preview/input" || r.Header.Get("X-Hiro-Token") != "test-token" {
			t.Error("wrong input channel")
		}
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
		}
		inputs <- body
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(`{"ok":true,"data":{"sent":true}}`))
	}))
	defer server.Close()
	u, _ := url.Parse(server.URL)
	port, _ := strconv.Atoi(u.Port())
	img := image.NewRGBA(image.Rect(0, 0, 720, 1280))
	for y := 0; y < 1280; y++ {
		for x := 0; x < 720; x++ {
			img.Set(x, y, color.RGBA{240, 200, 160, 255})
		}
	}
	var previewImage image.Image = img
	if path := os.Getenv("HIRO_PREVIEW_FRAME"); path != "" {
		file, err := os.Open(path)
		if err != nil {
			t.Fatal(err)
		}
		defer file.Close()
		previewImage, _, err = image.Decode(file)
		if err != nil {
			t.Fatal(err)
		}
	}
	p := &livePreview{checked: true, conn: previewConnection{Enabled: true, Port: port, Token: "test-token"}, frame: previewImage, at: time.Now(), running: true}
	s := &state{preview: p, busy: map[string]bool{}}
	h := plugintest.New(nil)
	v := &plugin.JobView{Job: &plugin.Job{ID: "j1"}, State: "running"}
	tt := ui.NewTester(func(c *ui.Context) { s.scrcpyFrame(c, h, v, 300) }, 360, 640)
	tt.Frame()
	tt.ClickAt(150, 250)
	if len(inputs) != 0 {
		t.Fatal("automatic mode accepted preview input")
	}
	v.State = "takeover"
	tt.Frame()
	tt.ClickAt(150, 250)
	if len(inputs) != 0 {
		t.Fatal("preview accepted input before the pause checkpoint")
	}
	v.Job.PauseReady = true
	tt.Frame()
	tt.ClickAt(150, 250)
	if len(inputs) != 1 {
		t.Fatalf("input count: %d", len(inputs))
	}
	input := <-inputs
	if input["kind"] != "tap" || input["job"] != "j1" {
		t.Fatalf("input: %+v", input)
	}
	if out := os.Getenv("HIRO_PREVIEW_OUT"); out != "" {
		if err := os.MkdirAll(out, 0755); err != nil {
			t.Fatal(err)
		}
		f, err := os.Create(filepath.Join(out, "scrcpy-takeover.png"))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, tt.Image()); err != nil {
			t.Fatal(err)
		}
	}
	tt.Press(150, 250)
	if !p.down {
		t.Fatal("preview did not capture pointer down")
	}
	p.frame, p.at = image.NewRGBA(image.Rect(0, 0, 1280, 720)), time.Now()
	tt.Frame()
	tt.Release(150, 250)
	if p.down || len(inputs) != 0 {
		t.Fatal("preview accepted a gesture across a frame size change")
	}
}

func TestTakeoverHintRequiresInteractivePreview(t *testing.T) {
	const interactive = "已暂停自动操作。可直接点击或拖动预览画面，处理完成后点击「继续」。"
	const fallback = "已暂停自动操作。在游戏内处理完成后点击「继续」恢复运行。"
	for _, tc := range []struct {
		name string
		p    *livePreview
		want string
	}{
		{"absent", nil, fallback},
		{"unchecked", &livePreview{conn: previewConnection{Enabled: true}}, fallback},
		{"disabled", &livePreview{checked: true}, fallback},
		{"stopped", &livePreview{checked: true, conn: previewConnection{Enabled: true}, stopped: true}, fallback},
		{"reconnecting", &livePreview{checked: true, conn: previewConnection{Enabled: true}, err: "EOF"}, fallback},
		{"interactive", &livePreview{checked: true, conn: previewConnection{Enabled: true}}, interactive},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := &state{preview: tc.p}
			h := plugintest.New(nil)
			v := &plugin.JobView{Job: &plugin.Job{ID: "j1", Kind: "scan-memories", PauseReady: true}, State: "takeover"}
			tt := ui.NewTester(func(c *ui.Context) { s.details(c, h, v, v.Job.ID, false) }, 600, 600)
			tt.Frame()
			if !tt.HasText(tc.want) {
				t.Fatalf("missing %q: %v", tc.want, tt.Texts())
			}
		})
	}
}

func TestPreviewClearsIdleTakeoverDuringJob(t *testing.T) {
	p := &livePreview{
		checked: true, conn: previewConnection{Enabled: true}, running: true,
		frame: image.NewRGBA(image.Rect(0, 0, 720, 1280)), at: time.Now(), manual: true,
	}
	s := &state{preview: p}
	h := plugintest.New(nil)
	v := &plugin.JobView{Job: &plugin.Job{ID: "j1"}, State: "failed"}
	tt := ui.NewTester(func(c *ui.Context) { s.scrcpyFrame(c, h, v, 300) }, 360, 720)
	for _, status := range []string{"running", "stopping"} {
		p.manual = true
		v.State = status
		tt.Frame()
		v.State = "done"
		tt.Frame()
		if p.manual || tt.HasText("已接管 · 可点击、拖动画面") || !tt.HasText("接管游戏") {
			t.Fatalf("retained idle takeover after %s", status)
		}
	}
}

func TestFailedJobCanTakeOverLivePreview(t *testing.T) {
	inputs := make(chan string, 4)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		inputs <- r.URL.Path
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(`{"ok":true,"data":{}}`))
	}))
	defer server.Close()
	u, _ := url.Parse(server.URL)
	port, _ := strconv.Atoi(u.Port())
	p := &livePreview{checked: true, conn: previewConnection{Enabled: true, Port: port, Token: "test"}, frame: image.NewRGBA(image.Rect(0, 0, 720, 1280)), at: time.Now(), running: true}
	if path := os.Getenv("HIRO_PREVIEW_FRAME"); path != "" {
		f, err := os.Open(path)
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		p.frame, _, err = image.Decode(f)
		if err != nil {
			t.Fatal(err)
		}
	}
	s := &state{preview: p, busy: map[string]bool{}}
	h := plugintest.New(nil)
	v := &plugin.JobView{Job: &plugin.Job{ID: "failed"}, State: "failed"}
	tt := ui.NewTester(func(c *ui.Context) { s.scrcpyFrame(c, h, v, 300) }, 360, 700)
	tt.Frame()
	tt.ClickAt(150, 250)
	if len(inputs) != 0 {
		t.Fatal("failed task accepted input before takeover")
	}
	if err := tt.Click("接管游戏"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !p.manual {
		t.Fatal("manual preview not enabled")
	}
	if out := os.Getenv("HIRO_PREVIEW_OUT"); out != "" {
		if err := os.MkdirAll(out, 0755); err != nil {
			t.Fatal(err)
		}
		f, err := os.Create(filepath.Join(out, "failed-task-takeover.png"))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, tt.Image()); err != nil {
			t.Fatal(err)
		}
	}
	if path := <-inputs; path != "/preview/control" {
		t.Fatal(path)
	}
	tt.ClickAt(150, 250)
	if path := <-inputs; path != "/preview/input" {
		t.Fatal(path)
	}
	if v.State != "failed" {
		t.Fatal("task result was overwritten")
	}
	if err := tt.Click("结束接管"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if p.manual {
		t.Fatal("manual preview not released")
	}
}

func TestPreviewSurvivesTaskChangeUntilExplicitStop(t *testing.T) {
	canceled := 0
	p := &livePreview{checked: true, conn: previewConnection{Enabled: true}, frame: image.NewRGBA(image.Rect(0, 0, 720, 1280)), at: time.Now(), running: true, cancel: func() { canceled++ }}
	s := &state{preview: p, busy: map[string]bool{}}
	h := plugintest.New(nil)
	v := &plugin.JobView{Job: &plugin.Job{ID: "old"}, State: "running"}
	tt := ui.NewTester(func(c *ui.Context) { s.scrcpyFrame(c, h, v, 300) }, 360, 720)
	tt.Frame()
	v.State = "failed"
	tt.Frame()
	v.Job.ID = "new"
	v.State = "running"
	tt.Frame()
	if s.preview != p || canceled != 0 {
		t.Fatal("task transition closed video")
	}
	if err := tt.Click("停止串流"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !p.stopped || canceled != 1 {
		t.Fatal("explicit stop did not cancel stream")
	}
	v.State = "failed"
	tt.Frame()
	if s.preview != p || !p.stopped || canceled != 1 {
		t.Fatal("stopped stream restarted automatically")
	}
}

func TestJobFrameKeepsScrcpyPreviewAfterTaskExitAndExplicitStop(t *testing.T) {
	canceled := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusServiceUnavailable)
		w.Write([]byte(`{"ok":false,"error":{"message":"scrcpy 会话未启动"}}`))
	}))
	defer server.Close()
	u, _ := url.Parse(server.URL)
	port, _ := strconv.Atoi(u.Port())
	p := &livePreview{
		checked: true,
		conn:    previewConnection{Enabled: true, Port: port, Token: "test"},
		frame:   image.NewRGBA(image.Rect(0, 0, 720, 1280)),
		at:      time.Now(),
		running: true,
		err:     "实时画面暂时断开，正在重连：EOF",
		cancel:  func() { canceled++ },
	}
	defer p.stopStream()
	s := &state{preview: p, busy: map[string]bool{}}
	h := plugintest.New(map[string]string{
		"game preview": `{"enabled":true,"port":` + strconv.Itoa(port) + `,"token":"test","manual":false}`,
	})
	for _, st := range []string{"failed", "stopped", "done", "lost"} {
		v := &plugin.JobView{Job: &plugin.Job{ID: "j-" + st}, State: st}
		tt := ui.NewTester(func(c *ui.Context) { s.jobFrame(c, h, v, 300) }, 360, 720)
		tt.Frame()
		if !tt.HasText("停止串流") {
			t.Fatalf("%s state dropped live scrcpy frame: %v", st, tt.Texts())
		}
	}
	v := &plugin.JobView{Job: &plugin.Job{ID: "j-err"}, State: "failed"}
	tt := ui.NewTester(func(c *ui.Context) { s.jobFrame(c, h, v, 300) }, 360, 720)
	tt.Frame()
	if !tt.HasText("重连预览") {
		t.Fatal("expected reconnect button while reconnecting")
	}
	if err := tt.Click("停止串流"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if canceled != 1 || !p.stopped || p.err != "" || tt.HasText("重连预览") {
		t.Fatalf("stop stream did not clean reconnect state: canceled=%d stopped=%v err=%q texts=%v", canceled, p.stopped, p.err, tt.Texts())
	}
	if !tt.HasText("开始串流") {
		t.Fatal("expected start stream button after stopping")
	}
	if err := tt.Click("开始串流"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if p.stopped || p.frame == nil || p.bitmap == nil {
		t.Fatalf("start stream lost retained frame: stopped=%v frame=%v bitmap=%v", p.stopped, p.frame != nil, p.bitmap != nil)
	}
}

func TestOldFailedJobHidesTakeoverWhileAnotherJobIsLive(t *testing.T) {
	p := &livePreview{
		checked: true,
		conn:    previewConnection{Enabled: true},
		frame:   image.NewRGBA(image.Rect(0, 0, 720, 1280)),
		at:      time.Now(),
		running: true,
	}
	s := &state{preview: p, busy: map[string]bool{}}
	h := plugintest.New(nil)
	h.Live = "other-live-job"
	v := &plugin.JobView{Job: &plugin.Job{ID: "old-failed"}, State: "failed"}
	tt := ui.NewTester(func(c *ui.Context) { s.jobFrame(c, h, v, 300) }, 360, 720)
	tt.Frame()
	if tt.HasText("接管游戏") {
		t.Fatal("old failed job offered idle takeover while another job was live")
	}
}

func TestStatusPageKeepsScrcpyRegardlessOfTaskState(t *testing.T) {
	p := &livePreview{checked: true, conn: previewConnection{Enabled: true}, frame: image.NewRGBA(image.Rect(0, 0, 720, 1280)), at: time.Now(), running: true}
	if path := os.Getenv("HIRO_PREVIEW_FRAME"); path != "" {
		f, err := os.Open(path)
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		p.frame, _, err = image.Decode(f)
		if err != nil {
			t.Fatal(err)
		}
	}
	s := &state{preview: p, busy: map[string]bool{}, review: map[string]string{}, reviewE: map[string]string{}}
	h := plugintest.New(nil)
	v := &plugin.JobView{Job: &plugin.Job{ID: "scan", Kind: "scan-memories", Summary: "增量补扫回忆"}, State: "running"}
	h.Jobs["scan"] = v
	firstFrame := p.frame
	p.frame = nil
	tt := ui.NewTester(func(c *ui.Context) { s.page(c, h, "job:scan") }, 1200, 900)
	if !tt.HasText("等待实时画面…") {
		t.Fatalf("missing first-frame hint: %v", tt.Texts())
	}
	p.frame = firstFrame
	for _, state := range []string{"running", "stopped", "failed", "done", "paused", "takeover"} {
		v.State = state
		tt.Frame()
		if !tt.HasText("游戏实时画面") && !tt.HasText("已接管 · 可点击、拖动画面") {
			t.Fatalf("%s hid live preview: %v", state, tt.Texts())
		}
		if tt.HasText("暂无画面") {
			t.Fatalf("%s replaced stream with placeholder", state)
		}
		if state == "stopped" {
			if out := os.Getenv("HIRO_PREVIEW_OUT"); out != "" {
				if err := os.MkdirAll(out, 0755); err != nil {
					t.Fatal(err)
				}
				f, err := os.Create(filepath.Join(out, "status-stopped.png"))
				if err != nil {
					t.Fatal(err)
				}
				if err := png.Encode(f, tt.Image()); err != nil {
					t.Fatal(err)
				}
				f.Close()
			}
		}
	}
}

func TestDmmFormationPauseWaitsForCheckpoint(t *testing.T) {
	h := plugintest.New(nil)
	id := "dmm-formation"
	v := &plugin.JobView{Job: &plugin.Job{ID: id, Kind: "hajime", Summary: "初 · 开局准备"}, State: "paused"}
	h.Jobs[id] = v
	s := &state{}
	tt := ui.NewTester(func(c *ui.Context) { s.jobWide(c, h, id) }, 900, 670)
	for _, tc := range []struct {
		ready   bool
		label   string
		control string
		file    string
	}{
		{false, "等待暂停", "取消暂停", "dmm-pause-waiting.png"},
		{true, "已暂停", "继续", "dmm-pause-ready.png"},
	} {
		v.Job.PauseReady = tc.ready
		tt.Frame()
		if !tt.HasText(tc.label) || !tt.HasText(tc.control) || tt.HasText("已暂停") != tc.ready {
			t.Fatalf("checkpoint ready=%v: %v", tc.ready, tt.Texts())
		}
		if out := os.Getenv("HIRO_PAUSE_PREVIEW_OUT"); out != "" {
			f, err := os.Create(filepath.Join(out, tc.file))
			if err != nil {
				t.Fatal(err)
			}
			err = png.Encode(f, tt.Image())
			f.Close()
			if err != nil {
				t.Fatal(err)
			}
		}
	}
}
