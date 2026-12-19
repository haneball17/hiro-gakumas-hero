package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
)

// 设计 2026-12-04「看截图」：job_frame 拿到的画面作为图片交给模型；模型不收图就去掉图重试，并记住这个模型

var frameTool = ToolSpec{Name: "job frame", ToolName: "job_frame", Risk: "read", Help: "画面", Agent: true,
	Args: []ToolArg{{Name: "id", Type: "string", Required: true}}}

// frameHiro：假 hiro，job frame 回一张真的 jpg 文件路径
func frameHiro(t *testing.T) *Hiro {
	t.Helper()
	dir := t.TempDir()
	img := filepath.Join(dir, "f.jpg")
	_ = os.WriteFile(img, []byte{0xFF, 0xD8, 0xFF, 0xE0, 'j', 'p', 'g'}, 0o644)
	p := filepath.Join(dir, "hiro")
	script := `#!/bin/sh
case "$1 $2" in
  "job frame") echo '{"ok":true,"data":{"path":"` + filepath.ToSlash(img) + `","width":720,"height":1280}}' ;;
  *) echo '{"ok":false,"error":{"code":"unknown_command","message":"?"}}'; exit 2 ;;
esac
`
	_ = os.WriteFile(p, []byte(script), 0o755)
	return &Hiro{Command: scriptCommand(t, p)}
}

// imageLLM：第一次让模型调 job_frame，之后回一句话；rejectImages 时带图的请求回 400
func imageLLM(t *testing.T, rejectImages bool) (*httptest.Server, *[]string) {
	t.Helper()
	var mu sync.Mutex
	var bodies []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		mu.Lock()
		bodies = append(bodies, string(b))
		mu.Unlock()
		hasImage := strings.Contains(string(b), `"image_url"`)
		if rejectImages && hasImage {
			w.WriteHeader(400)
			_, _ = io.WriteString(w, `{"error":{"message":"unknown variant image_url, expected text"}}`)
			return
		}
		if !strings.Contains(string(b), `"role":"tool"`) {
			_, _ = io.WriteString(w, `{"choices":[{"message":{"role":"assistant","content":"","tool_calls":[{"id":"c1","type":"function","function":{"name":"job_frame","arguments":"{\"id\":\"J1\"}"}}]}}]}`)
			return
		}
		_, _ = io.WriteString(w, `{"choices":[{"message":{"role":"assistant","content":"看到了"}}]}`)
	}))
	t.Cleanup(srv.Close)
	return srv, &bodies
}

func imageAgent(h *Hiro, url, home string) *Agent {
	return &Agent{Hiro: h, Tools: []ToolSpec{frameTool}, Home: home,
		Provider: OpenAICompat{BaseURL: url, Model: "deepseek-chat", Key: "sk-test", Client: http.DefaultClient, Provider: "deepseek"}}
}

func TestAgentSendsJobFrameAsImage(t *testing.T) {
	srv, bodies := imageLLM(t, false)
	r, err := imageAgent(frameHiro(t), srv.URL, t.TempDir()).Ask(context.Background(), nil, "看看出错画面")
	if err != nil || r.Text != "看到了" {
		t.Fatalf("%v %q", err, r.Text)
	}
	last := (*bodies)[len(*bodies)-1]
	if !strings.Contains(last, `"image_url"`) || !strings.Contains(last, "data:image/jpeg;base64,") {
		t.Fatalf("第二次请求应带上图片：%s", last)
	}
	var req struct {
		Messages []json.RawMessage `json:"messages"`
	}
	_ = json.Unmarshal([]byte(last), &req)
	if len(req.Messages) == 0 {
		t.Fatal("请求里没有消息")
	}
}

func TestAgentDropsImagesWhenModelRejects(t *testing.T) {
	home := t.TempDir()
	srv, bodies := imageLLM(t, true)
	r, err := imageAgent(frameHiro(t), srv.URL, home).Ask(context.Background(), nil, "看看出错画面")
	if err != nil || r.Text != "看到了" {
		t.Fatalf("模型不收图时应去掉图重试：%v %q", err, r.Text)
	}
	if last := (*bodies)[len(*bodies)-1]; strings.Contains(last, `"image_url"`) {
		t.Fatal("重试时还带着图")
	}
	// 记住了：下一次直接不带图（不再白挨一次 400）
	n := len(*bodies)
	if _, err := imageAgent(frameHiro(t), srv.URL, home).Ask(context.Background(), nil, "再看一次"); err != nil {
		t.Fatal(err)
	}
	for _, b := range (*bodies)[n:] {
		if strings.Contains(b, `"image_url"`) {
			t.Fatal("记住不收图后还在发图")
		}
	}
}

func TestAgentImagesOff(t *testing.T) {
	srv, bodies := imageLLM(t, false)
	a := imageAgent(frameHiro(t), srv.URL, t.TempDir())
	a.ImagesOff = true
	if _, err := a.Ask(context.Background(), nil, "看看"); err != nil {
		t.Fatal(err)
	}
	for _, b := range *bodies {
		if strings.Contains(b, `"image_url"`) {
			t.Fatal("关了附截图还在发图")
		}
	}
}

// CodeRabbit #373：「不收图」按接口地址分开记：自定义服务商换了地址（模型名不变）要重新试一次附图
func TestNoImageKeyIncludesEndpoint(t *testing.T) {
	a := OpenAICompat{BaseURL: "https://a.example.com/v1", Provider: "custom", Model: "m"}
	b := OpenAICompat{BaseURL: "https://b.example.com/v1", Provider: "custom", Model: "m"}
	if a.modelKey() == b.modelKey() {
		t.Fatalf("不同地址的记录键不该一样：%q", a.modelKey())
	}
	if strings.Contains(OpenAICompat{BaseURL: "https://x", Model: "m", Key: "sk-secret"}.modelKey(), "sk-secret") {
		t.Fatal("记录键里不能有 Key")
	}
}

// 终审 I3：OpenRouter 等不收图时可能回 404；没提到图的 404 不算。存一次模型设置就清掉「不收图」记录（误判能恢复）
func TestRejectsImagesStatusCodes(t *testing.T) {
	mk := func(s string) error { return modelError("模型服务返回异常", "", errors.New(s)) }
	if !rejectsImages(mk("HTTP 404：No endpoints found that support image input")) {
		t.Error("404 + image 应算不收图")
	}
	if rejectsImages(mk("HTTP 404：model not found")) {
		t.Error("没提到图的 404 不算")
	}
	if rejectsImages(mk("HTTP 500：image server busy")) {
		t.Error("5xx 不算")
	}
}

func TestSavingModelSettingsClearsNoImageMemory(t *testing.T) {
	home := t.TempDir()
	p := filepath.Join(home, "agent", "no-image-models.json")
	_ = os.MkdirAll(filepath.Dir(p), 0o755)
	_ = os.WriteFile(p, []byte(`["|deepseek:deepseek-chat"]`), 0o644)
	a := &Assistant{Home: home, Keys: memKeys{}, Hiro: &Hiro{}}
	if err := a.Save(Settings{Provider: "deepseek"}, ""); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(p); !os.IsNotExist(err) {
		t.Fatal("存模型设置后应清掉不收图记录")
	}
}

// 设计 2026-12-04「出错时自动分析」：一轮里工具最多调 12 次；到了上限不再给工具，让模型按已查到的回答
func TestAgentCapsToolCallsPerRound(t *testing.T) {
	h, calls := recordingHiro(t)
	var mu sync.Mutex
	n := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		mu.Lock()
		n++
		mu.Unlock()
		if !strings.Contains(string(b), `"tools"`) { // 上限之后不再给工具：模型只能回答
			_, _ = io.WriteString(w, `{"choices":[{"message":{"role":"assistant","content":"按已查到的：原图没装全"}}]}`)
			return
		}
		two := `{"id":"a","type":"function","function":{"name":"info_supports","arguments":"{}"}},{"id":"b","type":"function","function":{"name":"info_supports","arguments":"{}"}}`
		_, _ = io.WriteString(w, `{"choices":[{"message":{"role":"assistant","content":"","tool_calls":[`+two+`]}}]}`)
	}))
	t.Cleanup(srv.Close)
	r, err := newTestAgent(h, srv.URL).Ask(context.Background(), nil, "查一下")
	if err != nil {
		t.Fatal(err)
	}
	if got := len(calls()); got > MaxToolCalls {
		t.Fatalf("工具调了 %d 次，超过上限 %d", got, MaxToolCalls)
	}
	if r.Text != "按已查到的：原图没装全" {
		t.Fatalf("到上限后应让模型按已查到的回答：%q", r.Text)
	}
}

// CodeRabbit #373 第二轮：模型名里带 vision 的「找不到模型」404 不算不收图；记录文件不存地址里的账号密码、权限 0600
func TestRejectsImagesIgnoresModelNameOn404(t *testing.T) {
	if rejectsImages(modelError("模型服务返回异常", "", errors.New("HTTP 404：model vision-v1 not found"))) {
		t.Fatal("模型名里的 vision 不该让 404 算成不收图")
	}
}

func TestNoImageMemoryHidesCredentialsAndIsPrivate(t *testing.T) {
	home := t.TempDir()
	a := &Agent{Home: home, Provider: OpenAICompat{BaseURL: "https://user:pw-secret@proxy.example/v1", Provider: "custom", Model: "m"}}
	a.markNoImage()
	p := filepath.Join(home, "agent", "no-image-models.json")
	b, err := os.ReadFile(p)
	if err != nil || strings.Contains(string(b), "pw-secret") || strings.Contains(string(b), "user:") || !strings.Contains(string(b), "proxy.example/v1") {
		t.Fatalf("记录里不能有账号密码：%s %v", b, err)
	}
	if runtime.GOOS != "windows" {
		if st, _ := os.Stat(p); st.Mode().Perm() != 0o600 {
			t.Fatalf("记录文件权限应是 0600：%v", st.Mode().Perm())
		}
	}
	if !a.noImage() {
		t.Fatal("去掉账号密码后仍要认得出同一个地址")
	}
}

// report_bundle 的结果做成「错误信息已整理好」卡（cockpit 插件画）
func TestAgentReportBundleBecomesCard(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "hiro")
	_ = os.WriteFile(p, []byte(`#!/bin/sh
echo '{"ok":true,"data":{"zip":"/x/issue-J9.zip","issue_url":"https://github.com/x","issue_title":"t","issue_body":"b","group_message":"g","privacy_note":"n"}}'
`), 0o755)
	srv, _ := fakeLLM(t,
		`{"role":"assistant","content":"","tool_calls":[{"id":"c1","type":"function","function":{"name":"report_bundle","arguments":"{\"id\":\"J9\"}"}}]}`,
		`{"role":"assistant","content":"整理好了"}`)
	tool := ToolSpec{Name: "report bundle", ToolName: "report_bundle", Risk: "read", Help: "打包", Agent: true, Args: []ToolArg{{Name: "id", Type: "string", Required: true}}}
	a := &Agent{Hiro: &Hiro{Command: scriptCommand(t, p)}, Tools: []ToolSpec{tool}, Provider: OpenAICompat{BaseURL: srv.URL, Model: "m", Key: "sk-test", Client: http.DefaultClient}}
	r, err := a.Ask(context.Background(), nil, "帮我整理错误信息")
	if err != nil {
		t.Fatal(err)
	}
	if len(r.Cards) != 1 || r.Cards[0]["type"] != "issue-report" {
		t.Fatalf("应出一张 issue-report 卡：%+v", r.Cards)
	}
}
