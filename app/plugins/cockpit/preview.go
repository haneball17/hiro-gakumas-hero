package cockpit

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"image"
	"image/jpeg"
	"io"
	"math"
	"mime"
	"mime/multipart"
	"net/http"
	"sync"
	"time"

	"github.com/egoist/mygo/ui"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

type previewConnection struct {
	Enabled bool   `json:"enabled"`
	Port    int    `json:"port"`
	Token   string `json:"token"`
	Manual  bool   `json:"manual"`
}

var previewStreamClient = &http.Client{}

type livePreview struct {
	checked      bool
	checking     bool
	retryAt      time.Time
	conn         previewConnection
	cancel       context.CancelFunc
	gen          uint64
	mu           sync.Mutex
	frame        image.Image
	at           time.Time
	err          string
	running      bool
	inputErr     string
	bitmap       *ui.Bitmap // only touched by the UI thread
	shown        time.Time
	down         bool
	downW, downH int
	x, y         float32
	pressed      time.Time
	sending      bool
	manual       bool
	stopped      bool
}

func (p *livePreview) interactive() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.checked && p.conn.Enabled && !p.stopped && p.err == ""
}

func (p *livePreview) stopStream() {
	p.stopped = true
	p.mu.Lock()
	p.gen++
	p.err = ""
	p.running = false
	cancel := p.cancel
	p.cancel = nil
	p.mu.Unlock()
	if cancel != nil {
		cancel()
	}
}

func (p *livePreview) probe(services ui.Services, h plugin.Host, keepExisting bool) {
	if p.checking {
		return
	}
	p.checking = true
	h.Go(func() func() {
		var conn previewConnection
		err := h.Call(context.Background(), []string{"game", "preview"}).Decode(&conn)
		return func() {
			p.checking = false
			if err != nil {
				if !keepExisting {
					p.retryAt = time.Now().Add(2 * time.Second)
				} else {
					p.mu.Lock()
					shouldStart := !p.stopped && p.conn.Enabled && !p.running
					p.mu.Unlock()
					if shouldStart {
						p.start(services, h)
					}
				}
				return
			}
			p.retryAt = time.Time{}
			p.checked = true
			p.mu.Lock()
			p.conn = conn
			running := p.running
			p.mu.Unlock()
			p.manual = conn.Manual
			if conn.Enabled && !p.stopped && !running {
				p.start(services, h)
			}
		}
	})
}

func (p *livePreview) start(services ui.Services, h plugin.Host) {
	ctx, cancel := context.WithCancel(context.Background())
	p.mu.Lock()
	prev := p.cancel
	p.gen++
	gen := p.gen
	p.cancel = cancel
	p.running = true
	p.mu.Unlock()
	if prev != nil {
		prev()
	}
	go func() {
		for ctx.Err() == nil {
			err := p.read(ctx, services)
			if ctx.Err() != nil {
				break
			}
			p.mu.Lock()
			if p.gen == gen {
				p.err = fmt.Sprintf("实时画面暂时断开，正在重连：%v", err)
			}
			p.mu.Unlock()
			services.Invalidate()
			select {
			case <-ctx.Done():
			case <-time.After(time.Second):
				var conn previewConnection
				if h.Call(ctx, []string{"game", "preview"}).Decode(&conn) == nil && conn.Enabled {
					p.mu.Lock()
					if p.gen == gen {
						p.conn = conn
					}
					p.mu.Unlock()
				}
			}
		}
		p.mu.Lock()
		if p.gen == gen {
			p.running = false
		}
		p.mu.Unlock()
		services.Invalidate()
	}()
}

func (p *livePreview) read(ctx context.Context, services ui.Services) error {
	p.mu.Lock()
	conn := p.conn
	p.mu.Unlock()
	req, err := http.NewRequestWithContext(ctx, "GET", fmt.Sprintf("http://127.0.0.1:%d/preview", conn.Port), nil)
	if err != nil {
		return err
	}
	req.Header.Set("X-Hiro-Token", conn.Token)
	res, err := previewStreamClient.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		var reply struct {
			Error struct {
				Message string `json:"message"`
			} `json:"error"`
		}
		if json.NewDecoder(io.LimitReader(res.Body, 4096)).Decode(&reply) == nil && reply.Error.Message != "" {
			return fmt.Errorf("%s", reply.Error.Message)
		}
		return fmt.Errorf("尚无实时画面，请先启动游戏任务，再重连预览")
	}
	_, params, err := mime.ParseMediaType(res.Header.Get("Content-Type"))
	if err != nil {
		return err
	}
	reader := multipart.NewReader(res.Body, params["boundary"])
	for {
		part, err := reader.NextPart()
		if err != nil {
			return fmt.Errorf("实时画面已断开：%w", err)
		}
		img, err := jpeg.Decode(part)
		part.Close()
		if err != nil {
			return err
		}
		p.mu.Lock()
		if ctx.Err() == nil {
			p.frame, p.at, p.err = img, time.Now(), ""
		}
		p.mu.Unlock()
		services.Invalidate()
	}
}

// previewPoint maps the contained image, excluding the bars around landscape video.
func previewPoint(x, y, width, height float32, iw, ih int) (float32, float32, bool) {
	scale := min(width/float32(iw), height/float32(ih))
	w, h := float32(iw)*scale, float32(ih)*scale
	x, y = (x-(width-w)/2)/w, (y-(height-h)/2)/h
	return x, y, x >= 0 && y >= 0 && x < 1 && y < 1
}

func (s *state) scrcpyFrame(c *ui.Context, h plugin.Host, v *plugin.JobView, width float32) bool {
	if s.preview == nil {
		s.preview = &livePreview{}
	}
	p := s.preview
	idle := h.LiveJob() == "" && (v == nil || (!v.Live() && v.State != "stopping"))
	if !p.checked && !p.checking && (p.retryAt.IsZero() || !time.Now().Before(p.retryAt)) {
		p.probe(c.Services(), h, false)
	}
	if !idle {
		p.manual = false
	}
	p.mu.Lock()
	enabled := p.conn.Enabled
	p.mu.Unlock()
	if !p.checked || !enabled {
		return false
	}
	p.mu.Lock()
	img, at, problem, running := p.frame, p.at, p.err, p.running
	p.mu.Unlock()
	if !running && problem == "" && !p.stopped && !p.checking {
		p.start(c.Services(), h)
	}
	if img != nil && at != p.shown {
		if p.bitmap == nil {
			p.bitmap = ui.NewBitmap(img)
		} else {
			p.bitmap.Update(img)
		}
		p.shown = at
	}
	height := width * 16 / 9
	manual := idle && p.manual
	if !idle && v != nil && v.Job != nil {
		manual = v.DisplayState() == "takeover" && !s.busy[v.Job.ID]
	}
	manual = manual && !p.stopped && problem == ""
	ui.Column(c).Gap(kit.S3).Width(width).Children(func() {
		label := "游戏实时画面"
		if p.stopped {
			label = "串流已停止 · 保留最后画面"
		}
		if manual {
			label = "已接管 · 可点击、拖动画面"
		}
		frameCaption(c, label, !p.stopped && problem == "" && img != nil)
		box := ui.Box(c).Key("scrcpy-video").Size(width, height).Radius(kit.R12).Clip().Background(frameDark)
		if manual && img != nil {
			iw, ih := img.Bounds().Dx(), img.Bounds().Dy()
			box = box.HandleInput(func(ev ui.InputEvent) bool {
				if ev.Button != 0 || p.sending {
					return false
				}
				x, y, inside := previewPoint(ev.X, ev.Y, width, height, iw, ih)
				switch ev.Kind {
				case ui.InputPointerDown:
					p.down, p.x, p.y, p.pressed = inside, x, y, time.Now()
					p.downW, p.downH = iw, ih
					return inside
				case ui.InputPointerUp:
					if !p.down {
						return false
					}
					p.down = false
					if ev.Canceled || !inside || iw != p.downW || ih != p.downH {
						return true
					}
					body := map[string]any{"kind": "tap", "x": p.x, "y": p.y, "width": iw, "height": ih}
					if v != nil && v.Job != nil {
						body["job"] = v.Job.ID
					}
					if math.Hypot(float64(x-p.x)*float64(width), float64(y-p.y)*float64(height)) > 4 {
						body["kind"], body["x2"], body["y2"] = "swipe", x, y
						body["duration"] = min(5.0, max(0.02, time.Since(p.pressed).Seconds()))
					}
					p.sending = true
					h.Go(func() func() {
						err := p.post("input", body)
						return func() {
							p.sending = false
							p.inputErr = ""
							if err != nil {
								p.inputErr = err.Error()
							}
						}
					})
					return true
				}
				return false
			})
		}
		box.Children(func() {
			if p.bitmap != nil {
				ui.Image(c, p.bitmap).Size(width, height).Fit(ui.Contain)
			} else {
				ui.Column(c).Size(width, height).Center().Children(func() { kit.Note(c, "等待实时画面…") })
			}
		})
		if idle && img != nil && !p.stopped {
			label := "接管游戏"
			if p.manual {
				label = "结束接管"
			}
			if kit.Secondary(c, label).Disabled(p.sending).Clicked() {
				enabled := !p.manual
				p.sending = true
				h.Go(func() func() {
					err := p.post("control", map[string]any{"manual": enabled})
					return func() {
						p.sending = false
						p.inputErr = ""
						if err == nil {
							p.manual = enabled
						} else {
							p.inputErr = err.Error()
						}
					}
				})
			}
		}
		if p.stopped {
			if kit.Secondary(c, "开始串流").Clicked() {
				p.mu.Lock()
				p.err = ""
				p.mu.Unlock()
				p.stopped = false
				p.probe(c.Services(), h, true)
			}
		} else if kit.Secondary(c, "停止串流").Clicked() {
			p.stopStream()
		}
		if !p.stopped && problem != "" {
			ui.Text(c, problem).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
			if kit.Secondary(c, "重连预览").Clicked() {
				p.stopStream()
				p.stopped = false
				p.probe(c.Services(), h, true)
			}
		}
		if p.inputErr != "" {
			ui.Text(c, p.inputErr).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
	})
	return true
}

func (p *livePreview) post(action string, body map[string]any) error {
	p.mu.Lock()
	conn := p.conn
	p.mu.Unlock()
	data, err := json.Marshal(body)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "POST", fmt.Sprintf("http://127.0.0.1:%d/preview/%s", conn.Port, action), bytes.NewReader(data))
	if err != nil {
		return err
	}
	req.Header.Set("X-Hiro-Token", conn.Token)
	req.Header.Set("Content-Type", "application/json")
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	var reply struct {
		OK    bool `json:"ok"`
		Error struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(res.Body, 65536)).Decode(&reply); err != nil {
		return err
	}
	if !reply.OK {
		return fmt.Errorf("%s", reply.Error.Message)
	}
	return nil
}
