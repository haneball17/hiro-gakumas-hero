package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// 状态和事件直接问 hiro 服务（本机端口 + 令牌），不再每次起一个 Python 进程。
func TestStatusAndEventsGoStraightToTheService(t *testing.T) {
	var paths []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Hiro-Token") != "tok" {
			w.WriteHeader(401)
			return
		}
		b, _ := io.ReadAll(r.Body)
		paths = append(paths, r.URL.Path+" "+string(b))
		_, _ = io.WriteString(w, `{"ok":true,"data":{"current":null,"recent":[]}}`)
	}))
	defer srv.Close()
	home := t.TempDir()
	port := srv.URL[strings.LastIndex(srv.URL, ":")+1:]
	info, _ := json.Marshal(map[string]any{"port": mustAtoi(port), "token": "tok", "pid": 1})
	_ = os.WriteFile(filepath.Join(home, "service.json"), info, 0o600)
	t.Setenv("HIRO_HOME", home)
	// 进程那条路会失败：证明没走它
	h := &Hiro{Command: []string{filepath.Join(home, "no-such-hiro")}}
	r := h.Call(context.Background(), []string{"run", "status"})
	if !r.OK || r.Exit != 0 {
		t.Fatalf("status %+v", r)
	}
	r = h.Call(context.Background(), []string{"run", "events", "--job", "j1", "--since", "7"})
	if !r.OK {
		t.Fatalf("events %+v", r)
	}
	if len(paths) != 2 || paths[0] != "/status {}" || !strings.Contains(paths[1], `"job":"j1"`) || !strings.Contains(paths[1], `"since":7`) {
		t.Fatalf("paths %v", paths)
	}
}

func TestFallsBackToTheCommandWhenNoService(t *testing.T) {
	t.Setenv("HIRO_HOME", t.TempDir())
	h := &Hiro{Command: fakeHiro(t)}
	r := h.Call(context.Background(), []string{"ok", "x"})
	if !r.OK {
		t.Fatalf("%+v", r)
	}
}

func TestRunStartUsesPrepareEndpointAndPreservesPending(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HIRO_HOME", home)
	t.Setenv("HIRO_CLI", "")
	t.Setenv("HIRO_AGENT_SANDBOX", "")
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		if r.URL.Path != "/run/prepare-start" || r.Header.Get("X-Hiro-Token") != "tok" || string(body) != `{"args":["hajime","--command","resume"]}` {
			t.Errorf("请求：%s %q", r.URL.Path, body)
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		_, _ = io.WriteString(w, `{"ok":true,"exit":3,"data":{"pending":{"id":"abc","command":"run start","access":"all","plan":{"label":"编成"}}}}`)
	}))
	defer srv.Close()
	port := srv.URL[strings.LastIndex(srv.URL, ":")+1:]
	info, _ := json.Marshal(map[string]any{"port": mustAtoi(port), "token": "tok"})
	if err := os.WriteFile(filepath.Join(home, "service.json"), info, 0o600); err != nil {
		t.Fatal(err)
	}
	// 不存在的程序确保这次没有启动 CLI。
	h := &Hiro{Command: []string{filepath.Join(home, "no-such-hiro")}}
	r := h.Call(context.Background(), []string{"run", "start", "hajime", "--command", "resume"})
	if !r.OK || r.Exit != PendingExit || r.Pending == nil || r.Pending.ID != "abc" || r.Pending.Access != "all" || r.Pending.Plan["label"] != "编成" {
		t.Fatalf("待确认记录没有保留：%+v", r)
	}
}

func TestPreviewStartStreamsFromService(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HIRO_HOME", home)
	t.Setenv("HIRO_CLI", "")
	t.Setenv("HIRO_AGENT_SANDBOX", "")
	seen := make(chan string, 1)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Preview bool `json:"preview"`
		}
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil || !req.Preview || r.URL.Path != "/run/prepare-start" {
			t.Error("页面开局须请求服务中的预览")
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		_, _ = io.WriteString(w, `{"ok":true,"data":{"exam_check_pending":true,"pending":{"id":"preview"}}}`+"\n")
		w.(http.Flusher).Flush()
		select {
		case id := <-seen:
			if id != "preview" {
				t.Error(id)
			}
		case <-time.After(3 * time.Second):
			t.Error("最终响应前没有收到预览卡")
		}
		_, _ = io.WriteString(w, `{"ok":true,"exit":3,"data":{"pending":{"id":"preview"},"exam_warning":""}}`+"\n")
	}))
	defer srv.Close()
	port := srv.URL[strings.LastIndex(srv.URL, ":")+1:]
	info, _ := json.Marshal(serviceInfo{Port: mustAtoi(port), Token: "tok"})
	if err := os.WriteFile(filepath.Join(home, "service.json"), info, 0o600); err != nil {
		t.Fatal(err)
	}
	h := &Hiro{Command: []string{filepath.Join(home, "no-such-hiro")}}
	r := h.PreviewStart(context.Background(), []string{"run", "start", "hajime"}, func(p Pending) { seen <- p.ID })
	if !r.OK || r.Pending == nil || r.Pending.ID != "preview" {
		t.Fatalf("%+v", r)
	}
}

func TestPrepareStartFallsBackOrReturnsServiceError(t *testing.T) {
	for _, tc := range []struct {
		name, body, code string
		status           int
	}{
		{"old_service", `{"ok":false}`, "hiro_missing", http.StatusNotFound},
		{"expired_token", `{"ok":false}`, "hiro_missing", http.StatusUnauthorized},
		{"incomplete_reply", `{"ok":true`, "hiro_missing", http.StatusOK},
		{"server_error", `{"ok":false}`, "hiro_missing", http.StatusInternalServerError},
		{"cli_error", `{"ok":false,"exit":2,"error":{"code":"bad_args","message":"缺参数"}}`, "bad_args", http.StatusOK},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := t.TempDir()
			t.Setenv("HIRO_HOME", home)
			t.Setenv("HIRO_CLI", "")
			t.Setenv("HIRO_AGENT_SANDBOX", "")
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(tc.status)
				_, _ = io.WriteString(w, tc.body)
			}))
			defer srv.Close()
			port := srv.URL[strings.LastIndex(srv.URL, ":")+1:]
			info, _ := json.Marshal(map[string]any{"port": mustAtoi(port), "token": "tok"})
			if err := os.WriteFile(filepath.Join(home, "service.json"), info, 0o600); err != nil {
				t.Fatal(err)
			}
			h := &Hiro{Command: []string{filepath.Join(home, "no-such-hiro")}}
			r := h.Call(context.Background(), []string{"run", "start", "daily"})
			if r.Error == nil || r.Error.Code != tc.code {
				t.Fatalf("got %+v, want %s", r.Error, tc.code)
			}
		})
	}
}

func TestPrepareStartTimeoutDoesNotRetryViaCLI(t *testing.T) {
	oldClient := prepareStartClient
	prepareStartClient = &http.Client{Timeout: 250 * time.Millisecond}
	t.Cleanup(func() { prepareStartClient = oldClient })
	for _, sendPartialBody := range []bool{false, true} {
		name := "response_headers"
		if sendPartialBody {
			name = "response_body"
		}
		t.Run(name, func(t *testing.T) {
			home := t.TempDir()
			t.Setenv("HIRO_HOME", home)
			t.Setenv("HIRO_CLI", "")
			t.Setenv("HIRO_AGENT_SANDBOX", "")
			received, release := make(chan struct{}), make(chan struct{})
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				close(received)
				if sendPartialBody {
					_, _ = io.WriteString(w, `{"ok":true`)
					w.(http.Flusher).Flush()
				}
				<-release
			}))
			defer srv.Close()
			defer close(release)
			port := srv.URL[strings.LastIndex(srv.URL, ":")+1:]
			info, _ := json.Marshal(serviceInfo{Port: mustAtoi(port), Token: "tok"})
			if err := os.WriteFile(filepath.Join(home, "service.json"), info, 0o600); err != nil {
				t.Fatal(err)
			}
			h := &Hiro{Command: []string{filepath.Join(home, "no-such-hiro")}}
			r := h.Call(context.Background(), []string{"run", "start", "daily"})
			select {
			case <-received:
			default:
				t.Fatal("请求未到达服务")
			}
			if r.Error == nil || r.Error.Code != "prepare_start_timeout" {
				t.Fatalf("服务已接收请求，超时后不应走 CLI：%+v", r)
			}
		})
	}
}

func mustAtoi(s string) int { n, _ := strconv.Atoi(s); return n }
