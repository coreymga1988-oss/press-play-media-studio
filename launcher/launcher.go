//go:build windows

package main

import (
	"archive/zip"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

// The app, scripts, web interface, and the two supplied Windows dependencies
// are compiled into this launcher. Python and FFmpeg are provisioned privately
// beside the launcher on first run, without a machine-wide installation.
//
//go:embed all:payload
var embedded embed.FS

//go:embed update-config.json
var updateConfigJSON []byte

// appVersion is overridden by the Windows release workflow from the Git tag.
var appVersion = "0.7.12"

const (
	productName   = "PressPlayAnime Media Studio"
	pythonVersion = "3.13.17"
	pythonZipURL  = "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
	getPipURL     = "https://bootstrap.pypa.io/get-pip.py"
	ffmpegZipURL  = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
	ffmpegHashURL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256"
)

var state = struct {
	sync.RWMutex
	Stage    string `json:"stage"`
	Detail   string `json:"detail"`
	Progress int    `json:"progress"`
	Ready    bool   `json:"ready"`
	AppURL   string `json:"app_url"`
	Error    string `json:"error"`
	DataDir  string `json:"data_dir"`
}{Stage: "Starting", Detail: "Preparing the local application", Progress: 1}

type desktopUpdateSnapshot struct {
	Status           string `json:"status"`
	Detail           string `json:"detail"`
	Progress         int    `json:"progress"`
	CurrentVersion   string `json:"current_version"`
	AvailableVersion string `json:"available_version,omitempty"`
	ReadyToInstall   bool   `json:"ready_to_install"`
	Error            string `json:"error,omitempty"`
}

var desktopUpdateState = struct {
	sync.RWMutex
	desktopUpdateSnapshot
}{desktopUpdateSnapshot: desktopUpdateSnapshot{Status: "idle", Detail: "Updates have not been checked yet", CurrentVersion: appVersion}}
var desktopUpdateCheckMu sync.Mutex
var launcherControlToken string

var backendMu sync.Mutex
var backendCmd *exec.Cmd
var backendDone chan error
var backendJob syscall.Handle

var desktopMu sync.Mutex
var desktopCmd *exec.Cmd
var desktopDone chan error
var desktopJob syscall.Handle

var launcherInstanceMutex syscall.Handle

const windowsErrorAlreadyExists = 183

func acquireLauncherInstanceMutex() (bool, error) {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	create := kernel32.NewProc("CreateMutexW")
	name, _ := syscall.UTF16PtrFromString(`Local\PressPlayAnimeMediaStudio_Launcher`)
	h, _, callErr := create.Call(0, 0, uintptr(unsafe.Pointer(name)))
	if h == 0 {
		return false, fmt.Errorf("CreateMutexW failed: %v", callErr)
	}
	if errno, ok := callErr.(syscall.Errno); ok && uint32(errno) == windowsErrorAlreadyExists {
		_ = syscall.CloseHandle(syscall.Handle(h))
		return false, nil
	}
	launcherInstanceMutex = syscall.Handle(h)
	return true, nil
}

func closeLauncherInstanceMutex() {
	if launcherInstanceMutex != 0 {
		_ = syscall.CloseHandle(launcherInstanceMutex)
		launcherInstanceMutex = 0
	}
}

// updateHelperInProgress prevents a fresh launcher from racing the helper while
// it replaces the executable on disk after the previous app instance exits.
func updateHelperInProgress() bool {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	open := kernel32.NewProc("OpenMutexW")
	name, _ := syscall.UTF16PtrFromString(`Local\PressPlayAnimeMediaStudio_Update`)
	h, _, _ := open.Call(0x00100000, 0, uintptr(unsafe.Pointer(name))) // SYNCHRONIZE
	if h == 0 {
		return false
	}
	_ = syscall.CloseHandle(syscall.Handle(h))
	return true
}

func newInstanceID() (string, error) {
	var data [20]byte
	if _, err := rand.Read(data[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(data[:]), nil
}

// JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE is the Windows kill-on-last-handle-close flag.
const jobObjectLimitKillOnJobClose = 0x00002000

type jobObjectBasicLimitInformation struct {
	PerProcessUserTimeLimit int64
	PerJobUserTimeLimit     int64
	LimitFlags              uint32
	MinimumWorkingSetSize   uintptr
	MaximumWorkingSetSize   uintptr
	ActiveProcessLimit      uint32
	Affinity                uintptr
	PriorityClass           uint32
	SchedulingClass         uint32
}

// createKillOnCloseJob creates a Windows Job Object whose entire process tree
// is terminated automatically when the launcher closes its handle.
func createKillOnCloseJob() (syscall.Handle, error) {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	create := kernel32.NewProc("CreateJobObjectW")
	setInfo := kernel32.NewProc("SetInformationJobObject")
	h, _, callErr := create.Call(0, 0)
	if h == 0 {
		return 0, fmt.Errorf("CreateJobObjectW failed: %v", callErr)
	}
	info := jobObjectBasicLimitInformation{LimitFlags: jobObjectLimitKillOnJobClose}
	// JobObjectBasicLimitInformation = 2.
	ok, _, callErr := setInfo.Call(h, 2, uintptr(unsafe.Pointer(&info)), unsafe.Sizeof(info))
	if ok == 0 {
		syscall.CloseHandle(syscall.Handle(h))
		return 0, fmt.Errorf("SetInformationJobObject failed: %v", callErr)
	}
	return syscall.Handle(h), nil
}

func assignProcessToJob(job syscall.Handle, pid int) error {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	openProcess := kernel32.NewProc("OpenProcess")
	assign := kernel32.NewProc("AssignProcessToJobObject")
	// PROCESS_TERMINATE | PROCESS_SET_QUOTA are required for assignment.
	process, _, callErr := openProcess.Call(0x0001|0x0100, 0, uintptr(uint32(pid)))
	if process == 0 {
		return fmt.Errorf("OpenProcess failed: %v", callErr)
	}
	defer syscall.CloseHandle(syscall.Handle(process))
	ok, _, callErr := assign.Call(uintptr(job), process)
	if ok == 0 {
		return fmt.Errorf("AssignProcessToJobObject failed: %v", callErr)
	}
	return nil
}

func closeBackendJob() {
	backendMu.Lock()
	job := backendJob
	backendJob = 0
	backendMu.Unlock()
	if job != 0 {
		// Closing this handle kills any remaining backend descendants.
		_ = syscall.CloseHandle(job)
	}
}

// startDesktopHost opens the bootstrap status page in the standalone
// PyInstaller-packaged pywebview process. The status page later navigates that
// same native window to the FastAPI UI; no external browser is launched.
func startDesktopHost(dataDir, statusURL string) error {
	hostDir := filepath.Join(dataDir, "app", "desktop_host")
	hostExe := filepath.Join(hostDir, "desktop_host.exe")
	if _, err := os.Stat(hostExe); err != nil {
		return fmt.Errorf("The native desktop host is missing (%s). Rebuild the Windows application with Build-Windows-EXE.bat so PyInstaller can package and embed it: %w", hostExe, err)
	}
	// PyInstaller 6 places the interpreter DLL and collected runtime files in
	// an underscore-prefixed _internal directory. Go's plain `//go:embed`
	// pattern omits underscore-prefixed paths, so the launcher uses
	// `all:payload` and verifies the interpreter DLL before starting the host.
	pythonDLL := filepath.Join(hostDir, "_internal", "python313.dll")
	if _, err := os.Stat(pythonDLL); err != nil {
		return fmt.Errorf("the native desktop host is incomplete: its bundled Python runtime is missing (%s). Rebuild with the updated source using `//go:embed all:payload`: %w", pythonDLL, err)
	}
	logFile, err := os.OpenFile(filepath.Join(dataDir, "desktop-host.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err != nil {
		return err
	}
	cmd := exec.Command(hostExe, statusURL)
	cmd.Dir = hostDir
	cmd.Env = append(os.Environ(), "PPA_APP_DATA_DIR="+dataDir)
	cmd.Stdout, cmd.Stderr = logFile, logFile
	if err := cmd.Start(); err != nil {
		_ = logFile.Close()
		return fmt.Errorf("could not start the native WebView window: %w", err)
	}

	job, jobErr := createKillOnCloseJob()
	if jobErr != nil {
		logLine(dataDir, "WARNING: could not create desktop-host process Job Object: "+jobErr.Error())
	} else if assignErr := assignProcessToJob(job, cmd.Process.Pid); assignErr != nil {
		logLine(dataDir, "WARNING: could not assign desktop host to process Job Object: "+assignErr.Error())
		_ = syscall.CloseHandle(job)
	} else {
		desktopMu.Lock()
		desktopJob = job
		desktopMu.Unlock()
	}

	done := make(chan error, 1)
	desktopMu.Lock()
	desktopCmd = cmd
	desktopDone = done
	desktopMu.Unlock()
	go func() {
		waitErr := cmd.Wait()
		_ = logFile.Close()
		done <- waitErr
		close(done)
	}()
	logLine(dataDir, "Started the native pywebview desktop host")

	// Catch immediate failures such as a missing WebView2 Runtime while
	// allowing slower machines time to initialize the native window.
	time.Sleep(1200 * time.Millisecond)
	select {
	case hostErr, ok := <-done:
		if !ok || hostErr == nil {
			return errors.New("The native desktop window closed during startup. Check desktop-host.log for details.")
		}
		return fmt.Errorf("The native desktop window could not start: %w. Check desktop-host.log for details", hostErr)
	default:
		return nil
	}
}

// closeDesktopJob shuts down the WebView host and any renderer processes it
// owns. Taskkill is the fallback when Windows refuses Job Object assignment.
func closeDesktopJob() {
	desktopMu.Lock()
	job := desktopJob
	cmd := desktopCmd
	desktopJob = 0
	desktopMu.Unlock()
	if job != 0 {
		_ = syscall.CloseHandle(job)
		return
	}
	if cmd != nil && cmd.Process != nil {
		taskkill := filepath.Join(os.Getenv("SystemRoot"), "System32", "taskkill.exe")
		if _, err := os.Stat(taskkill); err != nil {
			taskkill = "taskkill.exe"
		}
		kill := exec.Command(taskkill, "/PID", fmt.Sprint(cmd.Process.Pid), "/T", "/F")
		kill.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
		_ = kill.Run()
	}
}

func setState(stage, detail string, progress int) {
	state.Lock()
	state.Stage, state.Detail, state.Progress = stage, detail, progress
	if state.Progress < 0 {
		state.Progress = 0
	}
	if state.Progress > 100 {
		state.Progress = 100
	}
	state.Unlock()
}

func setError(err error) {
	state.Lock()
	state.Error = err.Error()
	state.Stage = "Setup could not finish"
	state.Detail = "See the setup log for details."
	state.Ready = false
	state.Unlock()
}

func statusJSON() []byte {
	state.RLock()
	snapshot := struct {
		Stage    string `json:"stage"`
		Detail   string `json:"detail"`
		Progress int    `json:"progress"`
		Ready    bool   `json:"ready"`
		AppURL   string `json:"app_url"`
		Error    string `json:"error"`
		DataDir  string `json:"data_dir"`
	}{Stage: state.Stage, Detail: state.Detail, Progress: state.Progress,
		Ready: state.Ready, AppURL: state.AppURL, Error: state.Error, DataDir: state.DataDir}
	state.RUnlock()
	b, _ := json.Marshal(snapshot)
	return b
}

const statusHTML = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PressPlayAnime Media Studio</title>
<style>
:root{color-scheme:dark;--ppa-bg:#07070d;--ppa-panel:#0f1017;--ppa-panel-2:#151820;--ppa-line:#1b3828;--ppa-text:#f5f5ee;--ppa-muted:#a8b2aa;--ppa-primary:#27df82;--ppa-accent:#adf76b;--ppa-shadow:0 30px 100px rgba(0,0,0,.6),0 0 40px rgba(39,223,130,.07);font-family:'DM Sans','Segoe UI',Arial,sans-serif;background:var(--ppa-bg);color:var(--ppa-text)}
*{box-sizing:border-box}
html,body{width:100%;min-height:100%;margin:0}
body{min-height:100vh;display:grid;place-items:center;padding:24px;background:radial-gradient(ellipse 70% 55% at 50% 0%,rgba(39,223,130,.11),transparent 70%),radial-gradient(ellipse 45% 35% at 100% 100%,rgba(173,247,107,.045),transparent 72%),#050709;color:var(--ppa-text)}
main{position:relative;isolation:isolate;overflow:hidden;width:min(540px,calc(100% - 8px));padding:38px 36px 32px;border:1px solid rgba(39,223,130,.28);border-radius:20px;background:linear-gradient(145deg,#111a15,#0e1112 75%);box-shadow:var(--ppa-shadow);text-align:center}
main::before{content:"";position:absolute;inset:0 0 auto;height:2px;background:linear-gradient(90deg,transparent,#18bc69 25%,#adf76b 50%,#18bc69 75%,transparent);opacity:.9}
main::after{content:"";position:absolute;z-index:-1;top:-180px;right:-140px;width:340px;height:340px;border-radius:50%;background:radial-gradient(circle,rgba(39,223,130,.09),transparent 68%);pointer-events:none}
h1{margin:0 0 9px;color:#f5f5ee;font:400 34px/1.05 'Bebas Neue','Arial Narrow','Segoe UI',sans-serif;letter-spacing:.045em;text-transform:uppercase}
h1::before{content:"";display:block;width:48px;height:48px;margin:0 auto 15px;background:url(data:image/png;base64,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) center/contain no-repeat;filter:drop-shadow(0 0 12px rgba(39,223,130,.3))}
.sub{max-width:420px;margin:0 auto 32px;color:#a8b2aa;font:400 12px/1.65 'DM Sans','Segoe UI',Arial,sans-serif}
.row{display:flex;justify-content:space-between;align-items:center;gap:14px;margin:0 0 11px;text-align:left}
.stage{display:flex;align-items:center;gap:9px;color:#bdf7d0;font:600 9px/1.4 'Orbitron','Segoe UI',sans-serif;letter-spacing:.13em;text-transform:uppercase}
.stage::before{content:"";width:7px;height:7px;flex:0 0 7px;border-radius:50%;background:#adf76b;box-shadow:0 0 12px rgba(173,247,107,.75);animation:ppa-pulse 1.7s ease-in-out infinite}
.pct{color:#adf76b;font:600 10px/1 'Orbitron','Segoe UI',sans-serif;font-variant-numeric:tabular-nums;letter-spacing:.04em}
.track{height:9px;overflow:hidden;border:1px solid #264431;border-radius:99px;background:#09110b;box-shadow:inset 0 1px 3px rgba(0,0,0,.5)}
.bar{position:relative;height:100%;width:1%;border-radius:99px;background:linear-gradient(90deg,#18bc69,#27df82,#adf76b);box-shadow:0 0 15px rgba(39,223,130,.35);transition:width .25s ease}
.bar::after{content:"";position:absolute;inset:0 auto 0 -55px;width:55px;background:linear-gradient(90deg,transparent,rgba(255,255,255,.32),transparent);animation:ppa-sweep 1.8s ease-in-out infinite}
.detail{min-height:42px;margin-top:15px;color:#a8b2aa;font:400 12px/1.65 'DM Sans','Segoe UI',Arial,sans-serif;text-align:left}
.path{margin-top:13px;color:#83dfbd;font:10px/1.5 Consolas,'Cascadia Mono',monospace;text-align:left;overflow-wrap:anywhere}
.note{margin-top:25px;padding-top:17px;border-top:1px solid rgba(39,223,130,.13);color:#718078;font:400 10px/1.6 'DM Sans','Segoe UI',Arial,sans-serif;text-align:left}
.error{display:none;margin-top:18px;padding:13px 14px;border:1px solid rgba(251,119,119,.35);border-radius:10px;background:rgba(75,25,31,.48);color:#ffdce1;font:11px/1.55 'DM Sans','Segoe UI',Arial,sans-serif;text-align:left;white-space:pre-wrap;overflow-wrap:anywhere}
@keyframes ppa-pulse{0%,100%{opacity:.65;box-shadow:0 0 6px rgba(173,247,107,.4)}50%{opacity:1;box-shadow:0 0 14px rgba(173,247,107,.9)}}
@keyframes ppa-sweep{0%{left:-60px}70%,100%{left:calc(100% + 60px)}}
@media(max-width:520px){body{padding:16px}main{padding:30px 22px 25px;border-radius:17px}h1{font-size:30px}h1::before{width:42px;height:42px;margin-bottom:13px}.sub{margin-bottom:25px}.note{margin-top:21px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;animation-iteration-count:1!important;scroll-behavior:auto!important;transition-duration:.01ms!important}}
</style></head><body><main><h1>PressPlayAnime Media Studio</h1><p class="sub">Preparing your local video encoding and Backblaze workspace</p><div class="row"><div class="stage" id="stage">Starting</div><div class="pct" id="pct">1%</div></div><div class="track"><div class="bar" id="bar"></div></div><div class="detail" id="detail">Preparing the local application</div><div id="path" class="path"></div><div id="error" class="error"></div><div class="note">First launch checks saved paths, PATH, standard application folders, and local fixed drives for FFmpeg, FFprobe, Shaka Packager, and the Backblaze B2 CLI before installing anything missing. Only missing dependencies are provisioned. The app's private Python runtime is installed alongside the application.</div></main>
<script>
async function tick(){try{const r=await fetch('/status',{cache:'no-store'});const s=await r.json();document.getElementById('stage').textContent=s.stage;document.getElementById('detail').textContent=s.detail;document.getElementById('pct').textContent=s.progress+'%';document.getElementById('bar').style.width=s.progress+'%';document.getElementById('path').textContent=s.data_dir?'Application files: '+s.data_dir:'';if(s.error){const e=document.getElementById('error');e.style.display='block';e.textContent=s.error+'\n\nPlease check bootstrap.log in the application data folder.';}if(s.ready&&s.app_url){document.getElementById('detail').textContent='Setup complete. Opening the application…';location.replace(s.app_url);return;}}catch(e){}setTimeout(tick,800)}tick();
</script></body></html>`

func startStatusServer(dataDir, controlToken string) (string, error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return "", err
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || !isLocal(r) {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = io.WriteString(w, statusHTML)
	})
	mux.HandleFunc("/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || !isLocal(r) {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(statusJSON())
	})
	controlAllowed := func(w http.ResponseWriter, r *http.Request, method string) bool {
		if r.Method != method || !isLocal(r) || controlToken == "" || r.Header.Get("X-PPA-Launcher-Token") != controlToken {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return false
		}
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Content-Type", "application/json")
		return true
	}
	mux.HandleFunc("/update/status", func(w http.ResponseWriter, r *http.Request) {
		if !controlAllowed(w, r, http.MethodGet) {
			return
		}
		_, _ = w.Write(desktopUpdateStatusJSON())
	})
	mux.HandleFunc("/update/check", func(w http.ResponseWriter, r *http.Request) {
		if !controlAllowed(w, r, http.MethodPost) {
			return
		}
		if err := startManualDesktopUpdateCheck(dataDir); err != nil {
			w.WriteHeader(http.StatusConflict)
			_, _ = io.WriteString(w, `{"error":"`+jsonEscape(err.Error())+`"}`)
			return
		}
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write(desktopUpdateStatusJSON())
	})
	server := &http.Server{Handler: mux, ReadHeaderTimeout: 3 * time.Second}
	go server.Serve(listener)
	return "http://" + listener.Addr().String() + "/", nil
}

func jsonEscape(value string) string {
	data, _ := json.Marshal(value)
	if len(data) >= 2 {
		return string(data[1 : len(data)-1])
	}
	return ""
}

func desktopUpdateStatusJSON() []byte {
	desktopUpdateState.RLock()
	snapshot := desktopUpdateState.desktopUpdateSnapshot
	desktopUpdateState.RUnlock()
	data, _ := json.Marshal(snapshot)
	return data
}

func setDesktopUpdateState(status, detail, version string, progress int, ready bool, errText string) {
	if progress < 0 {
		progress = 0
	}
	if progress > 100 {
		progress = 100
	}
	desktopUpdateState.Lock()
	desktopUpdateState.Status = status
	desktopUpdateState.Detail = detail
	desktopUpdateState.Progress = progress
	desktopUpdateState.CurrentVersion = appVersion
	desktopUpdateState.AvailableVersion = version
	desktopUpdateState.ReadyToInstall = ready
	desktopUpdateState.Error = errText
	desktopUpdateState.Unlock()
}

func isLocal(r *http.Request) bool {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return false
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

func messageBox(title, message string, flags uintptr) {
	user32 := syscall.NewLazyDLL("user32.dll")
	proc := user32.NewProc("MessageBoxW")
	t, _ := syscall.UTF16PtrFromString(title)
	m, _ := syscall.UTF16PtrFromString(message)
	proc.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), flags)
}

func appDataDirectory() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	exeDir := filepath.Dir(exe)
	candidate := filepath.Join(exeDir, "PressPlayAnimeMediaStudio_Data")
	if err := os.MkdirAll(candidate, 0755); err == nil {
		test := filepath.Join(candidate, ".write-test")
		if f, e := os.Create(test); e == nil {
			f.Close()
			os.Remove(test)
			return candidate, nil
		}
	}
	local := os.Getenv("LOCALAPPDATA")
	if local == "" {
		return "", errors.New("LOCALAPPDATA is unavailable and the application folder is not writable")
	}
	fallback := filepath.Join(local, "PressPlayAnimeMediaStudio")
	if err := os.MkdirAll(fallback, 0755); err != nil {
		return "", err
	}
	return fallback, nil
}

func logLine(dataDir, line string) {
	_ = os.MkdirAll(dataDir, 0755)
	f, err := os.OpenFile(filepath.Join(dataDir, "bootstrap.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err == nil {
		defer f.Close()
		fmt.Fprintf(f, "%s  %s\r\n", time.Now().Format(time.RFC3339), line)
	}
}

func extractEmbedded(dataDir string) error {
	appRoot := filepath.Join(dataDir, "app")
	return fs.WalkDir(embedded, "payload", func(path string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if d.IsDir() {
			return nil
		}
		rel, err := filepath.Rel("payload", path)
		if err != nil {
			return err
		}
		dest := filepath.Join(appRoot, rel)
		if err := os.MkdirAll(filepath.Dir(dest), 0755); err != nil {
			return err
		}
		content, err := embedded.ReadFile(path)
		if err != nil {
			return err
		}
		if old, err := os.ReadFile(dest); err == nil && len(old) == len(content) {
			// Re-extract if content differs; length alone is not a correctness check.
			if string(old) == string(content) {
				return nil
			}
		}
		return os.WriteFile(dest, content, 0644)
	})
}

func httpDownload(url, dest, label string, minPct, maxPct int, dataDir string) (string, error) {
	client := &http.Client{Timeout: 0}
	req, err := http.NewRequest(http.MethodGet, url, nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio/1.0")
	resp, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("%s download failed: %w", label, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("%s download returned HTTP %s", label, resp.Status)
	}
	if err := os.MkdirAll(filepath.Dir(dest), 0755); err != nil {
		return "", err
	}
	f, err := os.Create(dest)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	total := resp.ContentLength
	buf := make([]byte, 1024*1024)
	var done int64
	lastUpdate := time.Now()
	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if _, err := f.Write(buf[:n]); err != nil {
				return "", err
			}
			h.Write(buf[:n])
			done += int64(n)
			if total > 0 && time.Since(lastUpdate) > 300*time.Millisecond {
				pct := minPct + int(float64(maxPct-minPct)*float64(done)/float64(total))
				setState(label, fmt.Sprintf("Downloaded %.1f / %.1f MB", float64(done)/(1024*1024), float64(total)/(1024*1024)), pct)
				lastUpdate = time.Now()
			}
		}
		if readErr == io.EOF {
			break
		}
		if readErr != nil {
			return "", readErr
		}
	}
	if done == 0 {
		return "", fmt.Errorf("%s download was empty", label)
	}
	if err := f.Sync(); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func fetchText(url string) (string, error) {
	client := &http.Client{Timeout: 45 * time.Second}
	req, _ := http.NewRequest(http.MethodGet, url, nil)
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio/1.0")
	resp, err := client.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return "", fmt.Errorf("HTTP %s", resp.Status)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 128*1024))
	return string(b), err
}

func safeUnzip(zipPath, destination string, binOnly bool) error {
	r, err := zip.OpenReader(zipPath)
	if err != nil {
		return err
	}
	defer r.Close()
	for _, zf := range r.File {
		name := strings.ReplaceAll(zf.Name, "\\", "/")
		if strings.HasPrefix(name, "/") || strings.Contains(name, "../") || strings.Contains(name, ":") {
			continue
		}
		var rel string
		if binOnly {
			parts := strings.Split(name, "/")
			idx := -1
			for i, p := range parts {
				if strings.EqualFold(p, "bin") {
					idx = i
					break
				}
			}
			if idx < 0 || idx+1 >= len(parts) {
				continue
			}
			rel = filepath.Join(parts[idx+1:]...)
		} else {
			rel = filepath.FromSlash(name)
		}
		if rel == "." || rel == "" {
			continue
		}
		out := filepath.Join(destination, rel)
		if !strings.HasPrefix(strings.ToLower(filepath.Clean(out)), strings.ToLower(filepath.Clean(destination)+string(os.PathSeparator))) {
			continue
		}
		if zf.FileInfo().IsDir() {
			_ = os.MkdirAll(out, 0755)
			continue
		}
		if err := os.MkdirAll(filepath.Dir(out), 0755); err != nil {
			return err
		}
		rc, err := zf.Open()
		if err != nil {
			return err
		}
		wf, err := os.Create(out)
		if err != nil {
			rc.Close()
			return err
		}
		_, copyErr := io.Copy(wf, rc)
		closeErr := wf.Close()
		rc.Close()
		if copyErr != nil {
			return copyErr
		}
		if closeErr != nil {
			return closeErr
		}
	}
	return nil
}

func runHidden(exe, dir string, args ...string) (string, error) {
	cmd := exec.Command(exe, args...)
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	out, err := cmd.CombinedOutput()
	if err != nil {
		return string(out), fmt.Errorf("%s %s failed: %v\n%s", filepath.Base(exe), strings.Join(args, " "), err, tail(string(out), 1800))
	}
	return string(out), nil
}

func tail(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[len(s)-n:]
}

func ensurePython(dataDir string) (string, error) {
	pythonDir := filepath.Join(dataDir, "python")
	pythonExe := filepath.Join(pythonDir, "python.exe")
	sitePackages := filepath.Join(pythonDir, "Lib", "site-packages")
	appRoot := filepath.Join(dataDir, "app")
	requirementsPath := filepath.Join(appRoot, "requirements.txt")
	requirementsBytes, err := os.ReadFile(requirementsPath)
	if err != nil {
		return "", fmt.Errorf("could not read the embedded application requirements: %w", err)
	}
	requirementsDigest := sha256.Sum256(requirementsBytes)
	requirementsHash := hex.EncodeToString(requirementsDigest[:])
	requirementsMarker := filepath.Join(pythonDir, ".ppa-requirements-sha256")

	if _, err := os.Stat(pythonExe); err == nil {
		if _, e := os.Stat(filepath.Join(sitePackages, "fastapi")); e == nil {
			if _, e = runHidden(pythonExe, dataDir, "-c", "import fastapi, uvicorn, pydantic"); e == nil {
				installedHashBytes, _ := os.ReadFile(requirementsMarker)
				if strings.TrimSpace(string(installedHashBytes)) == requirementsHash {
					return pythonDir, nil
				}
				setState("Updating application libraries", "The desktop app was updated; checking and installing any newly required Python packages", 35)
				out, installErr := runHidden(pythonExe, appRoot, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location", "--no-cache-dir", "--upgrade", "--target", sitePackages, "-r", requirementsPath)
				logLine(dataDir, "Python dependency refresh: "+tail(out, 6000))
				if installErr != nil {
					return "", fmt.Errorf("the updated application's Python dependencies could not be installed: %w", installErr)
				}
				if _, err := runHidden(pythonExe, appRoot, "-c", "import fastapi, uvicorn, pydantic; print('runtime libraries OK')"); err != nil {
					return "", err
				}
				if err := os.WriteFile(requirementsMarker, []byte(requirementsHash), 0644); err != nil {
					return "", err
				}
				logLine(dataDir, "Application Python dependencies are current for embedded requirements SHA-256 "+requirementsHash)
				return pythonDir, nil
			}
		}
	}
	setState("Setting up private Python", "Downloading the Windows embeddable Python runtime (no system-wide install)", 5)
	logLine(dataDir, "Downloading Python "+pythonVersion)
	zipPath := filepath.Join(dataDir, "downloads", "python-embed.zip")
	if _, err := httpDownload(pythonZipURL, zipPath, "Downloading private Python runtime", 5, 28, dataDir); err != nil {
		return "", err
	}
	if err := os.RemoveAll(pythonDir); err != nil {
		return "", err
	}
	if err := os.MkdirAll(pythonDir, 0755); err != nil {
		return "", err
	}
	setState("Installing private Python", "Extracting the embedded runtime", 29)
	if err := safeUnzip(zipPath, pythonDir, false); err != nil {
		return "", err
	}
	pthMatches, _ := filepath.Glob(filepath.Join(pythonDir, "python*._pth"))
	if len(pthMatches) == 0 {
		return "", errors.New("The Python embeddable package did not include its expected ._pth configuration")
	}
	pthPath := pthMatches[0]
	pth, err := os.ReadFile(pthPath)
	if err != nil {
		return "", err
	}
	lines := strings.Split(strings.ReplaceAll(string(pth), "\r\n", "\n"), "\n")
	kept := make([]string, 0, len(lines)+2)
	for _, line := range lines {
		trim := strings.TrimSpace(line)
		if strings.EqualFold(trim, "import site") || strings.EqualFold(trim, "Lib\\site-packages") || strings.EqualFold(trim, "Lib/site-packages") {
			continue
		}
		if strings.HasPrefix(trim, "#import site") {
			continue
		}
		kept = append(kept, line)
	}
	kept = append(kept, "Lib\\site-packages", "import site")
	if err := os.WriteFile(pthPath, []byte(strings.Join(kept, "\r\n")), 0644); err != nil {
		return "", err
	}
	if err := os.MkdirAll(sitePackages, 0755); err != nil {
		return "", err
	}
	setState("Installing private Python", "Installing pip inside the application's private runtime", 31)
	getPip := filepath.Join(pythonDir, "get-pip.py")
	if _, err := httpDownload(getPipURL, getPip, "Downloading pip bootstrap", 31, 34, dataDir); err != nil {
		return "", err
	}
	if out, err := runHidden(pythonExe, pythonDir, getPip, "--no-warn-script-location", "--no-cache-dir", "--target", sitePackages); err != nil {
		return "", fmt.Errorf("Could not install the private package installer: %w", err)
	} else {
		logLine(dataDir, "pip bootstrap: "+tail(out, 3000))
	}
	setState("Installing application libraries", "Installing FastAPI, Uvicorn, Pydantic, and their Windows-compatible wheels", 36)
	out, err := runHidden(pythonExe, appRoot, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location", "--no-cache-dir", "--upgrade", "--target", sitePackages, "-r", filepath.Join(appRoot, "requirements.txt"))
	logLine(dataDir, "Python package install: "+tail(out, 6000))
	if err != nil {
		return "", fmt.Errorf("Python application libraries could not be installed: %w", err)
	}
	if _, err := runHidden(pythonExe, appRoot, "-c", "import fastapi, uvicorn, pydantic; print('runtime libraries OK')"); err != nil {
		return "", err
	}
	_ = os.Remove(getPip)
	_ = os.WriteFile(filepath.Join(pythonDir, ".ppa-runtime-ready"), []byte(pythonVersion), 0644)
	if err := os.WriteFile(requirementsMarker, []byte(requirementsHash), 0644); err != nil {
		return "", err
	}
	logLine(dataDir, "Private Python runtime installed")
	return pythonDir, nil
}

func ensureFFmpeg(dataDir, pythonDir, foundFFmpeg, foundFFprobe string) (string, string, error) {
	// Reuse each discovered executable independently. A machine may have
	// FFmpeg but not FFprobe (or vice versa), so only the missing half needs
	// to come from the private FFmpeg package.
	managedBin := filepath.Join(dataDir, "tools", "ffmpeg", "bin")
	managedFFmpeg := filepath.Join(managedBin, "ffmpeg.exe")
	managedFFprobe := filepath.Join(managedBin, "ffprobe.exe")
	if foundFFmpeg == "" && validTool(managedFFmpeg, "ffmpeg") {
		foundFFmpeg = managedFFmpeg
	}
	if foundFFprobe == "" && validTool(managedFFprobe, "ffprobe") {
		foundFFprobe = managedFFprobe
	}
	if foundFFmpeg != "" && foundFFprobe != "" {
		return foundFFmpeg, foundFFprobe, nil
	}

	setState("Installing missing FFmpeg component", "A compatible installation was not found for every required executable; downloading the verified Essentials package", 52)
	zipPath := filepath.Join(dataDir, "downloads", "ffmpeg-release-essentials.zip")
	actual, err := httpDownload(ffmpegZipURL, zipPath, "Downloading FFmpeg Essentials", 52, 76, dataDir)
	if err != nil {
		return "", "", err
	}
	hashText, err := fetchText(ffmpegHashURL)
	if err != nil {
		return "", "", fmt.Errorf("Could not retrieve the FFmpeg publisher SHA-256 file: %w", err)
	}
	re := regexp.MustCompile(`(?i)[a-f0-9]{64}`)
	expected := re.FindString(hashText)
	if expected == "" {
		return "", "", errors.New("The FFmpeg publisher SHA-256 file did not contain a checksum")
	}
	if !strings.EqualFold(actual, expected) {
		return "", "", errors.New("FFmpeg SHA-256 verification failed; downloaded archive rejected")
	}
	stage := filepath.Join(dataDir, "tools", "ffmpeg-stage")
	_ = os.RemoveAll(stage)
	if err := os.MkdirAll(stage, 0755); err != nil {
		return "", "", err
	}
	if err := safeUnzip(zipPath, stage, true); err != nil {
		return "", "", err
	}
	if _, err := os.Stat(filepath.Join(stage, "ffmpeg.exe")); err != nil {
		return "", "", errors.New("The FFmpeg archive did not contain ffmpeg.exe")
	}
	if _, err := os.Stat(filepath.Join(stage, "ffprobe.exe")); err != nil {
		return "", "", errors.New("The FFmpeg archive did not contain ffprobe.exe")
	}
	// Python's official embeddable runtime carries the MSVC runtime DLLs needed
	// by Python itself. Copy any shared MSVC runtime files next to FFmpeg too.
	for _, name := range []string{"vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "concrt140.dll"} {
		src := filepath.Join(pythonDir, name)
		if b, err := os.ReadFile(src); err == nil {
			_ = os.WriteFile(filepath.Join(stage, name), b, 0644)
		}
	}
	if !validTool(filepath.Join(stage, "ffmpeg.exe"), "ffmpeg") {
		return "", "", errors.New("The downloaded FFmpeg executable failed its version test")
	}
	if !validTool(filepath.Join(stage, "ffprobe.exe"), "ffprobe") {
		return "", "", errors.New("The downloaded FFprobe executable failed its version test")
	}
	_ = os.RemoveAll(managedBin)
	if err := os.MkdirAll(filepath.Dir(managedBin), 0755); err != nil {
		return "", "", err
	}
	if err := os.Rename(stage, managedBin); err != nil {
		return "", "", err
	}
	_ = os.Remove(zipPath)
	logLine(dataDir, "FFmpeg package SHA-256 verified: "+actual)
	if foundFFmpeg == "" {
		foundFFmpeg = managedFFmpeg
	}
	if foundFFprobe == "" {
		foundFFprobe = managedFFprobe
	}
	return foundFFmpeg, foundFFprobe, nil
}

func installBundledTools(dataDir string, detected map[string]string) (map[string]string, error) {
	appTools := filepath.Join(dataDir, "app", "tools")
	result := map[string]string{}
	for _, item := range []struct{ key, srcName, folder, output string }{
		{"shaka", "shaka.exe", "shaka", "shaka.exe"},
		{"b2", "b2.exe", "b2", "b2.exe"},
	} {
		if detected[item.key] != "" {
			result[item.key] = detected[item.key]
			continue
		}
		src := filepath.Join(appTools, item.srcName)
		dest := filepath.Join(dataDir, "tools", item.folder, item.output)
		if _, err := os.Stat(src); err != nil {
			return nil, fmt.Errorf("Bundled dependency missing: %s", src)
		}
		if !validTool(dest, item.key) {
			if err := os.MkdirAll(filepath.Dir(dest), 0755); err != nil {
				return nil, err
			}
			if err := copyFile(src, dest); err != nil {
				return nil, err
			}
			if !validTool(dest, item.key) {
				return nil, fmt.Errorf("Bundled %s did not pass its executable check", item.key)
			}
		}
		result[item.key] = dest
		logLine(dataDir, fmt.Sprintf("Using bundled %s at %s because no installed copy was found", item.key, dest))
	}
	return result, nil
}

func ensureSettings(dataDir string, dependencyPaths map[string]string) error {
	settingsPath := filepath.Join(dataDir, "settings.json")
	settings := map[string]any{}
	if b, err := os.ReadFile(settingsPath); err == nil {
		_ = json.Unmarshal(b, &settings)
	}
	defaults := map[string]string{
		"ffmpeg_path":        dependencyPaths["ffmpeg"],
		"ffprobe_path":       dependencyPaths["ffprobe"],
		"shaka_path":         dependencyPaths["shaka"],
		"b2_path":            dependencyPaths["b2"],
		"work_root":          filepath.Join(os.Getenv("USERPROFILE"), "Videos", productName, "Work"),
		"output_root":        filepath.Join(os.Getenv("USERPROFILE"), "Videos", productName, "Output"),
		"tools_install_root": filepath.Join(dataDir, "tools"),
	}
	for k, v := range defaults {
		if strings.TrimSpace(v) == "" {
			continue
		}
		old, _ := settings[k].(string)
		// The discovery pass already validated saved paths. If it found a better
		// working location, update the saved value; otherwise keep user settings.
		if strings.TrimSpace(old) == "" || strings.HasSuffix(k, "_path") {
			settings[k] = v
		}
	}
	b, err := json.MarshalIndent(settings, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(settingsPath, b, 0644)
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.Create(dst)
	if err != nil {
		return err
	}
	_, cpErr := io.Copy(out, in)
	clErr := out.Close()
	if cpErr != nil {
		return cpErr
	}
	return clErr
}

func freePort() (int, error) {
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return 0, err
	}
	port := l.Addr().(*net.TCPAddr).Port
	l.Close()
	return port, nil
}

func startMediaStudio(dataDir, pythonDir, statusURL string) (string, error) {
	port, err := freePort()
	if err != nil {
		return "", err
	}
	instanceID, err := newInstanceID()
	if err != nil {
		return "", fmt.Errorf("could not create an application instance identifier: %w", err)
	}
	pythonw := filepath.Join(pythonDir, "pythonw.exe")
	if _, err := os.Stat(pythonw); err != nil {
		pythonw = filepath.Join(pythonDir, "python.exe")
	}
	appRoot := filepath.Join(dataDir, "app")
	logFile, err := os.OpenFile(filepath.Join(dataDir, "application-startup.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err != nil {
		return "", err
	}
	cmd := exec.Command(pythonw, filepath.Join(appRoot, "app.py"))
	cmd.Dir = appRoot
	controlURL := strings.TrimRight(statusURL, "/")
	cmd.Env = append(os.Environ(), "PPA_APP_DATA_DIR="+dataDir, fmt.Sprintf("PPA_PORT=%d", port), "PPA_SUPPRESS_BROWSER=1", "PPA_ENFORCE_SINGLE_INSTANCE=1", "PPA_INSTANCE_ID="+instanceID, "PPA_APP_VERSION="+appVersion, "PPA_LAUNCHER_CONTROL_URL="+controlURL, "PPA_LAUNCHER_CONTROL_TOKEN="+launcherControlToken)
	cmd.Stdout, cmd.Stderr = logFile, logFile
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	if err := cmd.Start(); err != nil {
		logFile.Close()
		return "", err
	}
	// All Python descendants inherit this job membership, so closing the EXE
	// cannot orphan python.exe, PowerShell, FFmpeg, Shaka, or B2 processes.
	if job, jobErr := createKillOnCloseJob(); jobErr != nil {
		logLine(dataDir, "WARNING: could not create backend process Job Object: "+jobErr.Error())
	} else if assignErr := assignProcessToJob(job, cmd.Process.Pid); assignErr != nil {
		logLine(dataDir, "WARNING: could not assign backend to process Job Object: "+assignErr.Error())
		_ = syscall.CloseHandle(job)
	} else {
		backendMu.Lock()
		backendJob = job
		backendMu.Unlock()
		logLine(dataDir, "Backend assigned to kill-on-close Windows Job Object")
	}
	appURL := fmt.Sprintf("http://127.0.0.1:%d/", port)
	done := make(chan error, 1)
	backendMu.Lock()
	backendCmd = cmd
	backendDone = done
	backendMu.Unlock()
	go func() {
		waitErr := cmd.Wait()
		_ = logFile.Close()
		done <- waitErr
		close(done)
	}()
	client := &http.Client{Timeout: 2 * time.Second}
	deadline := time.Now().Add(90 * time.Second)
	for time.Now().Before(deadline) {
		resp, requestErr := client.Get(appURL + "health")
		if requestErr == nil {
			var health struct {
				OK         bool   `json:"ok"`
				Version    string `json:"version"`
				InstanceID string `json:"instance_id"`
			}
			decodeErr := json.NewDecoder(resp.Body).Decode(&health)
			resp.Body.Close()
			if resp.StatusCode == 200 && decodeErr == nil && health.OK && health.Version == appVersion && health.InstanceID == instanceID {
				return appURL, nil
			}
			if resp.StatusCode == 200 && decodeErr == nil && health.OK {
				logLine(dataDir, fmt.Sprintf("A different local service answered the startup health check (version=%q). Refusing to attach the desktop window to a stale or unrelated instance.", health.Version))
				closeBackendJob()
				_ = cmd.Process.Kill()
				<-done
				return "", errors.New("A different PressPlayAnime Media Studio instance or local service is already responding. Close the older application window before starting another copy. The new instance was stopped safely.")
			}
		}
		select {
		case waitErr, ok := <-done:
			if !ok || waitErr == nil {
				return "", errors.New("The local Media Studio backend exited before it became ready. Review application-startup.log for details.")
			}
			return "", fmt.Errorf("The local Media Studio backend exited during startup: %w", waitErr)
		default:
		}
		setState("Starting Media Studio", "Starting and verifying the private local web interface", 97)
		time.Sleep(350 * time.Millisecond)
	}
	b, _ := os.ReadFile(filepath.Join(dataDir, "application-startup.log"))
	return "", fmt.Errorf("The local application did not start. %s", tail(string(b), 2400))
}

type dependencySpec struct {
	setting string
	names   []string
	args    [][]string
}

var dependencySpecs = map[string]dependencySpec{
	"ffmpeg":  {setting: "ffmpeg_path", names: []string{"ffmpeg.exe"}, args: [][]string{{"-version"}}},
	"ffprobe": {setting: "ffprobe_path", names: []string{"ffprobe.exe"}, args: [][]string{{"-version"}}},
	"shaka":   {setting: "shaka_path", names: []string{"shaka.exe", "packager.exe", "packager-win-x64.exe"}, args: [][]string{{"--version"}, {"--help"}}},
	"b2":      {setting: "b2_path", names: []string{"b2.exe", "b2-windows.exe"}, args: [][]string{{"--version"}, {"--help"}}},
}

func validTool(path, key string) bool {
	if strings.TrimSpace(path) == "" {
		return false
	}
	info, err := os.Stat(path)
	if err != nil || info.IsDir() {
		return false
	}
	spec, ok := dependencySpecs[key]
	if !ok {
		return false
	}
	for _, args := range spec.args {
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		cmd := exec.CommandContext(ctx, path, args...)
		cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
		_, runErr := cmd.CombinedOutput()
		cancel()
		if runErr == nil {
			return true
		}
	}
	return false
}

func readSavedSettings(dataDir string) map[string]any {
	settings := map[string]any{}
	b, err := os.ReadFile(filepath.Join(dataDir, "settings.json"))
	if err == nil {
		_ = json.Unmarshal(b, &settings)
	}
	return settings
}

func dependencySearchDirs() []string {
	var dirs []string
	add := func(v string) {
		if strings.TrimSpace(v) != "" {
			dirs = append(dirs, os.ExpandEnv(v))
		}
	}
	for _, d := range filepath.SplitList(os.Getenv("PATH")) {
		add(d)
	}
	local := os.Getenv("LOCALAPPDATA")
	roaming := os.Getenv("APPDATA")
	programFiles := os.Getenv("ProgramFiles")
	programFilesX86 := os.Getenv("ProgramFiles(x86)")
	programData := os.Getenv("ProgramData")
	profile := os.Getenv("USERPROFILE")
	windir := os.Getenv("WINDIR")
	for _, d := range []string{
		`C:\ffmpeg\bin`, `C:\tools`, `C:\tools\bin`, `C:\tools\ffmpeg\bin`,
		filepath.Join(programFiles, "FFmpeg", "bin"), filepath.Join(programFilesX86, "FFmpeg", "bin"),
		filepath.Join(programFiles, "Shaka Packager"), filepath.Join(programFiles, "Backblaze"),
		filepath.Join(programFilesX86, "Shaka Packager"), filepath.Join(programFilesX86, "Backblaze"),
		filepath.Join(local, "Programs"), filepath.Join(local, "Microsoft", "WinGet", "Links"),
		filepath.Join(local, "Microsoft", "WinGet", "Packages"), filepath.Join(roaming, "npm"),
		filepath.Join(profile, "scoop", "apps"), filepath.Join(profile, "scoop", "shims"),
		filepath.Join(profile, "bin"), filepath.Join(profile, "tools"),
		filepath.Join(programData, "chocolatey", "bin"), filepath.Join(programData, "chocolatey", "lib"),
		filepath.Join(windir, "System32"),
	} {
		add(d)
	}
	seen := map[string]bool{}
	result := make([]string, 0, len(dirs))
	for _, d := range dirs {
		clean := filepath.Clean(d)
		key := strings.ToLower(clean)
		if clean != "." && !seen[key] {
			seen[key] = true
			result = append(result, clean)
		}
	}
	return result
}

func quickFindTool(key, savedPath string) string {
	spec := dependencySpecs[key]
	candidates := []string{}
	if savedPath != "" {
		candidates = append(candidates, os.ExpandEnv(strings.Trim(savedPath, `"`)))
	}
	for _, name := range spec.names {
		if p, err := exec.LookPath(name); err == nil {
			candidates = append(candidates, p)
		}
	}
	for _, dir := range dependencySearchDirs() {
		for _, name := range spec.names {
			candidates = append(candidates, filepath.Join(dir, name))
		}
	}
	seen := map[string]bool{}
	for _, candidate := range candidates {
		candidate = filepath.Clean(candidate)
		keyPath := strings.ToLower(candidate)
		if seen[keyPath] {
			continue
		}
		seen[keyPath] = true
		if validTool(candidate, key) {
			return candidate
		}
	}
	return ""
}

func fixedDriveRoots() []string {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	getDrives := kernel32.NewProc("GetLogicalDrives")
	getType := kernel32.NewProc("GetDriveTypeW")
	mask, _, _ := getDrives.Call()
	var roots []string
	for i := 0; i < 26; i++ {
		if mask&(1<<uint(i)) == 0 {
			continue
		}
		root := fmt.Sprintf("%c:\\", byte('A'+i))
		ptr, err := syscall.UTF16PtrFromString(root)
		if err != nil {
			continue
		}
		driveType, _, _ := getType.Call(uintptr(unsafe.Pointer(ptr)))
		if driveType == 3 {
			roots = append(roots, root)
		} // DRIVE_FIXED only
	}
	return roots
}

func shouldSkipSearchDirectory(path string, depth int) bool {
	if depth > 18 {
		return true
	}
	name := strings.ToLower(filepath.Base(path))
	switch name {
	case "$recycle.bin", "system volume information", "windows", "winsxs", "softwaredistribution",
		"installer", "package cache", "windowsapps", "deliveryoptimization", "temp", "tmp",
		".git", ".svn", "node_modules", "__pycache__", "cache", "caches":
		return true
	}
	return false
}

func scanFixedDrives(dataDir string, missing map[string]bool) map[string]string {
	found := map[string]string{}
	wanted := map[string]string{}
	for key, spec := range dependencySpecs {
		if missing[key] {
			for _, n := range spec.names {
				wanted[strings.ToLower(n)] = key
			}
		}
	}
	roots := fixedDriveRoots()
	for _, root := range roots {
		if len(found) == len(missing) {
			break
		}
		setState("Searching for existing tools", "Scanning local fixed drive "+root+" before downloading missing dependencies", 8)
		logLine(dataDir, "Searching for tools on "+root)
		_ = filepath.WalkDir(root, func(path string, entry fs.DirEntry, walkErr error) error {
			if walkErr != nil {
				return nil
			} // inaccessible folders are skipped, not fatal
			if entry.IsDir() {
				if entry.Type()&os.ModeSymlink != 0 {
					return fs.SkipDir
				}
				if strings.EqualFold(filepath.Clean(path), filepath.Clean(dataDir)) {
					return fs.SkipDir
				}
				rel, _ := filepath.Rel(root, path)
				depth := 0
				if rel != "." {
					depth = strings.Count(rel, string(os.PathSeparator)) + 1
				}
				if path != root && shouldSkipSearchDirectory(path, depth) {
					return fs.SkipDir
				}
				return nil
			}
			key, ok := wanted[strings.ToLower(entry.Name())]
			if !ok || found[key] != "" {
				return nil
			}
			if validTool(path, key) {
				found[key] = path
				logLine(dataDir, "Discovered "+key+" at "+path)
				if len(found) == len(missing) {
					return fs.SkipAll
				}
			}
			return nil
		})
	}
	return found
}

func discoverDependencies(dataDir string) map[string]string {
	settings := readSavedSettings(dataDir)
	result := map[string]string{}
	missing := map[string]bool{}
	for _, key := range []string{"ffmpeg", "ffprobe", "shaka", "b2"} {
		spec := dependencySpecs[key]
		saved, _ := settings[spec.setting].(string)
		path := quickFindTool(key, saved)
		if path != "" {
			result[key] = path
			logLine(dataDir, "Found existing "+key+" at "+path)
		} else {
			missing[key] = true
			logLine(dataDir, "No valid "+key+" executable found in saved settings, PATH, or standard install folders")
		}
	}
	if len(missing) > 0 {
		for key, path := range scanFixedDrives(dataDir, missing) {
			result[key] = path
		}
	}
	for key := range missing {
		if result[key] == "" {
			logLine(dataDir, "No installed "+key+" found; will use bundled copy or install a private copy as appropriate")
		}
	}
	return result
}

type desktopUpdateConfig struct {
	Repository         string `json:"repository"`
	AssetName          string `json:"asset_name"`
	CheckIntervalHours int    `json:"check_interval_hours"`
	Enabled            bool   `json:"enabled"`
}

type githubReleaseResponse struct {
	TagName    string `json:"tag_name"`
	Draft      bool   `json:"draft"`
	Prerelease bool   `json:"prerelease"`
	Assets     []struct {
		Name               string `json:"name"`
		BrowserDownloadURL string `json:"browser_download_url"`
		Digest             string `json:"digest"`
		Size               int64  `json:"size"`
	} `json:"assets"`
}

type updateCheckCache struct {
	LastCheckedAt time.Time `json:"last_checked_at"`
	LatestTag     string    `json:"latest_tag,omitempty"`
}

type pendingDesktopUpdate struct {
	StagedPath     string `json:"staged_path"`
	ExpectedSHA256 string `json:"expected_sha256"`
	Version        string `json:"version"`
}

const maxDesktopUpdateBytes = int64(1024 * 1024 * 1024)

var semanticVersionPattern = regexp.MustCompile(`^v?(\d+)\.(\d+)\.(\d+)$`)
var githubRepositoryPattern = regexp.MustCompile(`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`)

func loadDesktopUpdateConfig() (desktopUpdateConfig, error) {
	var config desktopUpdateConfig
	if err := json.Unmarshal(updateConfigJSON, &config); err != nil {
		return config, fmt.Errorf("the embedded update configuration is invalid: %w", err)
	}
	if !config.Enabled || strings.TrimSpace(config.Repository) == "" {
		return config, nil
	}
	config.Repository = strings.TrimSpace(config.Repository)
	if !githubRepositoryPattern.MatchString(config.Repository) {
		return config, errors.New("the configured GitHub repository must use OWNER/REPOSITORY format")
	}
	if strings.TrimSpace(config.AssetName) == "" {
		config.AssetName = "PressPlayAnimeMediaStudio.exe"
	}
	if config.CheckIntervalHours < 1 || config.CheckIntervalHours > 168 {
		config.CheckIntervalHours = 6
	}
	return config, nil
}

func parseSemanticVersion(value string) ([3]uint64, bool) {
	var result [3]uint64
	match := semanticVersionPattern.FindStringSubmatch(strings.TrimSpace(value))
	if len(match) != 4 {
		return result, false
	}
	for i := 0; i < 3; i++ {
		part, err := strconv.ParseUint(match[i+1], 10, 64)
		if err != nil {
			return result, false
		}
		result[i] = part
	}
	return result, true
}

func isNewerSemanticVersion(candidate, current string) bool {
	newVersion, newOK := parseSemanticVersion(candidate)
	oldVersion, oldOK := parseSemanticVersion(current)
	if !newOK || !oldOK {
		return false
	}
	for i := range newVersion {
		if newVersion[i] != oldVersion[i] {
			return newVersion[i] > oldVersion[i]
		}
	}
	return false
}

func readUpdateCheckCache(path string) updateCheckCache {
	var cache updateCheckCache
	data, err := os.ReadFile(path)
	if err == nil {
		_ = json.Unmarshal(data, &cache)
	}
	return cache
}

func writeUpdateCheckCache(path, latestTag string) {
	cache := updateCheckCache{LastCheckedAt: time.Now().UTC(), LatestTag: latestTag}
	data, err := json.MarshalIndent(cache, "", "  ")
	if err != nil {
		return
	}
	tmp := path + ".tmp"
	if os.WriteFile(tmp, data, 0600) == nil {
		_ = os.Rename(tmp, path)
	}
}

func fetchLatestDesktopRelease(repo string) (githubReleaseResponse, error) {
	var release githubReleaseResponse
	endpoint := "https://api.github.com/repos/" + repo + "/releases/latest"
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return release, err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", "2026-03-10")
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio-AutoUpdater/1.0")
	client := &http.Client{Timeout: 35 * time.Second}
	resp, err := client.Do(req)
	if err != nil {
		return release, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return release, fmt.Errorf("GitHub release check returned HTTP %s", resp.Status)
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 2*1024*1024)).Decode(&release); err != nil {
		return release, fmt.Errorf("could not read the GitHub release information: %w", err)
	}
	if release.Draft || release.Prerelease {
		return release, errors.New("GitHub returned a draft or prerelease; only published stable releases are installed")
	}
	return release, nil
}

func downloadVerifiedDesktopUpdate(asset githubReleaseResponse, targetExe string, dataDir string, onProgress func(downloaded, total int64), onStage func(stage, detail string, progress int)) (string, string, error) {
	var selected *struct {
		Name               string `json:"name"`
		BrowserDownloadURL string `json:"browser_download_url"`
		Digest             string `json:"digest"`
		Size               int64  `json:"size"`
	}
	config, err := loadDesktopUpdateConfig()
	if err != nil {
		return "", "", err
	}
	for i := range asset.Assets {
		if asset.Assets[i].Name == config.AssetName {
			selected = &asset.Assets[i]
			break
		}
	}
	if selected == nil {
		return "", "", fmt.Errorf("GitHub release %s does not contain the required Windows asset %q", asset.TagName, config.AssetName)
	}
	parsedURL, err := url.Parse(selected.BrowserDownloadURL)
	if err != nil || parsedURL.Scheme != "https" || !strings.EqualFold(parsedURL.Hostname(), "github.com") || parsedURL.User != nil {
		return "", "", errors.New("the Windows update asset did not provide a valid HTTPS GitHub download URL")
	}
	if selected.Size < 1 || selected.Size > maxDesktopUpdateBytes {
		return "", "", fmt.Errorf("the Windows update asset size is outside the allowed range: %d bytes", selected.Size)
	}
	if !strings.HasPrefix(strings.ToLower(selected.Digest), "sha256:") {
		return "", "", errors.New("GitHub did not publish a SHA-256 asset digest; refusing an unverified application update")
	}
	expectedHash := strings.TrimPrefix(strings.ToLower(selected.Digest), "sha256:")
	if !regexp.MustCompile(`^[a-f0-9]{64}$`).MatchString(expectedHash) {
		return "", "", errors.New("GitHub published a malformed SHA-256 digest for the Windows update")
	}

	exeDir := filepath.Dir(targetExe)
	writeTest, err := os.CreateTemp(exeDir, ".ppa-update-write-test-*")
	if err != nil {
		return "", "", fmt.Errorf("the application folder is not writable, so the update cannot be installed automatically: %w", err)
	}
	writeTestPath := writeTest.Name()
	_ = writeTest.Close()
	_ = os.Remove(writeTestPath)

	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Minute)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, selected.BrowserDownloadURL, nil)
	if err != nil {
		return "", "", err
	}
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio-AutoUpdater/1.0")
	client := &http.Client{Timeout: 15 * time.Minute}
	resp, err := client.Do(req)
	if err != nil {
		return "", "", fmt.Errorf("could not download the Windows update: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", "", fmt.Errorf("the Windows update download returned HTTP %s", resp.Status)
	}
	if resp.ContentLength > maxDesktopUpdateBytes {
		return "", "", errors.New("the Windows update download exceeds the size limit")
	}
	if resp.ContentLength >= 0 && resp.ContentLength != selected.Size {
		return "", "", fmt.Errorf("the Windows update server reported %d bytes, but GitHub metadata specifies %d bytes", resp.ContentLength, selected.Size)
	}

	stageFile, err := os.CreateTemp(exeDir, ".PressPlayAnimeMediaStudio-update-*.exe")
	if err != nil {
		return "", "", fmt.Errorf("could not create a temporary update file next to the application: %w", err)
	}
	tempPath := stageFile.Name()
	keepTemp := false
	defer func() {
		_ = stageFile.Close()
		if !keepTemp {
			_ = os.Remove(tempPath)
		}
	}()
	digest := sha256.New()
	buf := make([]byte, 1024*1024)
	var written int64
	lastProgress := time.Time{}
	// GitHub's release metadata provides the authoritative asset size. Stop
	// reading at that exact byte count rather than waiting for a final HTTP EOF.
	// Some CDN/proxy paths can keep a response stream open after all bytes have
	// arrived; waiting for that extra EOF left startup stuck at 78%. The signed
	// SHA-256 digest authenticates the exact bytes we stage below.
	limitedBody := io.LimitReader(resp.Body, selected.Size)
	for {
		n, readErr := limitedBody.Read(buf)
		if n > 0 {
			if written+int64(n) > maxDesktopUpdateBytes {
				return "", "", errors.New("the Windows update download exceeded the size limit")
			}
			if _, err := stageFile.Write(buf[:n]); err != nil {
				return "", "", fmt.Errorf("could not write the downloaded update: %w", err)
			}
			_, _ = digest.Write(buf[:n])
			written += int64(n)
			if onProgress != nil && (time.Since(lastProgress) > 150*time.Millisecond || written == selected.Size) {
				onProgress(written, selected.Size)
				lastProgress = time.Now()
			}
		}
		if readErr != nil {
			if readErr != io.EOF {
				return "", "", fmt.Errorf("the Windows update download was interrupted: %w", readErr)
			}
			break
		}
	}
	if written == 0 || written > maxDesktopUpdateBytes {
		return "", "", errors.New("the Windows update download was empty or exceeded the size limit")
	}
	if written != selected.Size {
		return "", "", fmt.Errorf("the Windows update size did not match GitHub metadata (downloaded %d, expected %d bytes)", written, selected.Size)
	}
	if onStage != nil {
		onStage("verifying", "Download complete. Verifying GitHub SHA-256…", 81)
	}
	actualHash := hex.EncodeToString(digest.Sum(nil))
	if !strings.EqualFold(actualHash, expectedHash) {
		return "", "", errors.New("the Windows update failed SHA-256 verification and was rejected")
	}
	if err := stageFile.Close(); err != nil {
		return "", "", fmt.Errorf("could not close the downloaded update file: %w", err)
	}
	if onStage != nil {
		onStage("verifying", "Checking the saved executable on disk…", 85)
	}
	// Re-read the closed file from disk. This verifies that the staged bytes
	// actually match the digest, rather than trusting only the HTTP stream.
	diskFile, err := os.Open(tempPath)
	if err != nil {
		return "", "", fmt.Errorf("could not reopen the downloaded update for disk verification: %w", err)
	}
	diskHash := sha256.New()
	diskBytes, copyErr := io.Copy(diskHash, diskFile)
	closeErr := diskFile.Close()
	if copyErr != nil {
		return "", "", fmt.Errorf("could not verify the saved update file: %w", copyErr)
	}
	if closeErr != nil {
		return "", "", fmt.Errorf("could not close the saved update after verification: %w", closeErr)
	}
	if diskBytes != selected.Size {
		return "", "", fmt.Errorf("the saved update file has %d bytes, expected %d bytes", diskBytes, selected.Size)
	}
	verifiedDiskHash := hex.EncodeToString(diskHash.Sum(nil))
	if !strings.EqualFold(verifiedDiskHash, expectedHash) {
		return "", "", errors.New("the saved update file failed SHA-256 verification and was rejected")
	}
	if onStage != nil {
		onStage("staging", "The update is verified and ready for the installer…", 90)
	}
	// Keep the unique CreateTemp path. Replacing a fixed .update.exe name can
	// fail when a previous helper or antivirus scanner still holds that name.
	stagedPath := tempPath
	keepTemp = true
	logLine(dataDir, fmt.Sprintf("Downloaded, disk-verified, and staged GitHub release %s (%d bytes)", asset.TagName, written))
	return stagedPath, verifiedDiskHash, nil
}

func powershellExecutable() string {
	candidate := filepath.Join(os.Getenv("SystemRoot"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	if _, err := os.Stat(candidate); err == nil {
		return candidate
	}
	return "powershell.exe"
}

func startDesktopUpdateHelper(dataDir, stagedPath, expectedHash string, restartAfterUpdate bool) error {
	targetExe, err := os.Executable()
	if err != nil {
		return err
	}
	helperScript := filepath.Join(dataDir, "app", "scripts", "Apply-Desktop-Update.ps1")
	if _, err := os.Stat(helperScript); err != nil {
		return fmt.Errorf("the embedded update helper is missing (%s): %w", helperScript, err)
	}
	logPath := filepath.Join(dataDir, "update.log")
	cmd := exec.Command(
		powershellExecutable(), "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", helperScript,
		"-ParentProcessId", strconv.Itoa(os.Getpid()),
		"-TargetExe", targetExe,
		"-StagedExe", stagedPath,
		"-ExpectedSha256", expectedHash,
		"-LogPath", logPath,
		"-RestartAfterUpdate", strconv.FormatBool(restartAfterUpdate),
	)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("could not start the safe Windows update helper: %w", err)
	}
	if err := cmd.Process.Release(); err != nil {
		logLine(dataDir, "WARNING: could not release the update helper process handle: "+err.Error())
	}
	return nil
}

func pendingDesktopUpdatePath(dataDir string) string {
	return filepath.Join(dataDir, "pending-update.json")
}

func writePendingDesktopUpdate(dataDir string, update pendingDesktopUpdate) error {
	data, err := json.MarshalIndent(update, "", "  ")
	if err != nil {
		return err
	}
	path := pendingDesktopUpdatePath(dataDir)
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// applyPendingDesktopUpdate resumes an update staged by an earlier run whose
// helper was interrupted by Windows shutdown, sign-out, or a forced exit.
func applyPendingDesktopUpdate(dataDir string) bool {
	path := pendingDesktopUpdatePath(dataDir)
	data, err := os.ReadFile(path)
	if err != nil {
		return false
	}
	var pending pendingDesktopUpdate
	if err := json.Unmarshal(data, &pending); err != nil || pending.StagedPath == "" || !regexp.MustCompile(`^[a-fA-F0-9]{64}$`).MatchString(pending.ExpectedSHA256) {
		logLine(dataDir, "Discarding invalid pending update metadata")
		_ = os.Remove(path)
		return false
	}
	if _, err := os.Stat(pending.StagedPath); err != nil {
		logLine(dataDir, "Discarding pending update because its staged executable is missing")
		_ = os.Remove(path)
		_ = os.Remove(filepath.Join(dataDir, "update-check.json"))
		return false
	}
	if err := startDesktopUpdateHelper(dataDir, pending.StagedPath, pending.ExpectedSHA256, true); err != nil {
		logLine(dataDir, "Could not resume pending desktop update: "+err.Error())
		return false
	}
	logLine(dataDir, "Resuming a previously staged desktop update before normal startup")
	return true
}

func checkAndStageDesktopUpdate(dataDir string, startup bool) (bool, error) {
	config, err := loadDesktopUpdateConfig()
	if err != nil {
		setDesktopUpdateState("failed", "The update configuration could not be read", "", 0, false, err.Error())
		return false, err
	}
	if !config.Enabled || config.Repository == "" {
		message := "Automatic updates are not enabled in this build. Release builds must be published by the GitHub Actions release workflow."
		setDesktopUpdateState("disabled", message, "", 100, false, "")
		logLine(dataDir, message)
		return false, nil
	}

	setDesktopUpdateState("checking", "Checking GitHub for the latest stable Windows release…", "", 5, false, "")
	setState("Checking for updates", "Checking GitHub for the latest stable PressPlayAnime Media Studio release", 4)
	logLine(dataDir, "Checking GitHub for a newer stable desktop release before opening the main application")
	release, err := fetchLatestDesktopRelease(config.Repository)
	if err != nil {
		setDesktopUpdateState("failed", "The GitHub update check did not complete. The app will still start normally.", "", 0, false, err.Error())
		return false, err
	}
	cachePath := filepath.Join(dataDir, "update-check.json")
	if !isNewerSemanticVersion(release.TagName, appVersion) {
		writeUpdateCheckCache(cachePath, release.TagName)
		message := fmt.Sprintf("You're up to date. Installed version %s; latest stable release %s.", appVersion, release.TagName)
		setDesktopUpdateState("current", message, release.TagName, 100, false, "")
		logLine(dataDir, fmt.Sprintf("Desktop application is current (installed %s, latest GitHub release %s)", appVersion, release.TagName))
		return false, nil
	}

	logLine(dataDir, fmt.Sprintf("A newer desktop release is available: %s (installed %s)", release.TagName, appVersion))
	targetExe, err := os.Executable()
	if err != nil {
		return false, err
	}
	setDesktopUpdateState("downloading", fmt.Sprintf("Downloading version %s…", release.TagName), release.TagName, 10, false, "")
	setState("Downloading update", fmt.Sprintf("Downloading PressPlayAnime Media Studio %s", release.TagName), 10)
	stagedPath, digest, err := downloadVerifiedDesktopUpdate(release, targetExe, dataDir, func(downloaded, total int64) {
		percent := 10
		if total > 0 {
			percent = 10 + int(float64(downloaded)/float64(total)*68)
		}
		detail := fmt.Sprintf("Downloading %s · %s of %s", release.TagName, formatBytes(downloaded), formatBytes(total))
		setDesktopUpdateState("downloading", detail, release.TagName, percent, false, "")
		setState("Downloading update", detail, percent)
	}, func(stage, detail string, progress int) {
		setDesktopUpdateState(stage, detail, release.TagName, progress, false, "")
		label := "Verifying update"
		if stage == "staging" {
			label = "Preparing update"
		}
		setState(label, detail, progress)
	})
	if err != nil {
		setDesktopUpdateState("failed", "The update could not be downloaded. The current version will be kept.", release.TagName, 0, false, err.Error())
		return false, err
	}

	// The download routine has verified the GitHub byte count, stream digest, and
	// closed staged file from disk. Persist that exact unique path before handoff.
	setDesktopUpdateState("staging", "Saving the verified update handoff…", release.TagName, 93, false, "")
	setState("Preparing update installer", "Saving the verified update handoff…", 93)
	pending := pendingDesktopUpdate{StagedPath: stagedPath, ExpectedSHA256: digest, Version: release.TagName}
	if err := writePendingDesktopUpdate(dataDir, pending); err != nil {
		_ = os.Remove(stagedPath)
		setDesktopUpdateState("failed", "The verified update could not be prepared for installation.", release.TagName, 0, false, err.Error())
		return false, fmt.Errorf("could not save pending update metadata: %w", err)
	}
	writeUpdateCheckCache(cachePath, release.TagName)
	setDesktopUpdateState("ready", fmt.Sprintf("Version %s is downloaded and verified. Installation will begin when the app closes.", release.TagName), release.TagName, 100, true, "")
	setState("Update ready to install", fmt.Sprintf("Version %s is verified. Preparing the safe Windows installer…", release.TagName), 100)
	logLine(dataDir, fmt.Sprintf("Verified release %s is ready; installation will start after the current launcher closes", release.TagName))

	if startup {
		setState("Starting update installer", "The verified update is ready. Starting the Windows installer…", 100)
		if err := startDesktopUpdateHelper(dataDir, stagedPath, digest, true); err != nil {
			setDesktopUpdateState("failed", "The update is ready, but the installer could not be started. The current version is still installed.", release.TagName, 100, true, err.Error())
			return false, err
		}
		logLine(dataDir, "Startup update handoff started; the installer will replace the executable and relaunch the updated version")
		return true, nil
	}
	return false, nil
}

func formatBytes(value int64) string {
	if value < 0 {
		value = 0
	}
	const unit = 1024
	if value < unit {
		return fmt.Sprintf("%d B", value)
	}
	div, exp := int64(unit), 0
	for n := value / unit; n >= unit; n /= unit {
		div *= unit
		exp++
	}
	return fmt.Sprintf("%.1f %ciB", float64(value)/float64(div), "KMGTPE"[exp])
}

func startManualDesktopUpdateCheck(dataDir string) error {
	if !desktopUpdateCheckMu.TryLock() {
		return errors.New("an update check is already in progress")
	}
	setDesktopUpdateState("checking", "Checking GitHub for updates…", "", 4, false, "")
	go func() {
		defer desktopUpdateCheckMu.Unlock()
		_, err := checkAndStageDesktopUpdate(dataDir, false)
		if err != nil {
			logLine(dataDir, "Manual desktop update check failed: "+err.Error())
		}
	}()
	return nil
}

func startPendingDesktopUpdateAfterShutdown(dataDir string) {
	data, err := os.ReadFile(pendingDesktopUpdatePath(dataDir))
	if err != nil {
		return
	}
	var pending pendingDesktopUpdate
	if err := json.Unmarshal(data, &pending); err != nil || pending.StagedPath == "" || !regexp.MustCompile(`^[a-fA-F0-9]{64}$`).MatchString(pending.ExpectedSHA256) {
		logLine(dataDir, "Pending desktop update metadata is invalid; not starting the installer")
		return
	}
	if _, err := os.Stat(pending.StagedPath); err != nil {
		logLine(dataDir, "Pending desktop update file is missing; not starting the installer")
		return
	}
	if err := startDesktopUpdateHelper(dataDir, pending.StagedPath, pending.ExpectedSHA256, true); err != nil {
		logLine(dataDir, "Could not start the desktop update installer after shutdown: "+err.Error())
		return
	}
	logLine(dataDir, "Pending verified update installer started after the app closed")
}

func setupAndLaunch(dataDir, statusURL string) (bool, error) {
	state.Lock()
	state.DataDir = dataDir
	state.Unlock()
	logLine(dataDir, "Launcher started; OS="+runtime.GOOS+" arch="+runtime.GOARCH)
	setState("Preparing application files", "Unpacking the encoder, uploader, native desktop host, web interface, and supplied Windows tools", 2)
	if err := extractEmbedded(dataDir); err != nil {
		return false, err
	}
	pickerModule := filepath.Join(dataDir, "app", "windows_picker.py")
	if _, err := os.Stat(pickerModule); err != nil {
		return false, fmt.Errorf("the unified Windows Explorer picker module was not extracted (%s). Rebuild the app after confirming launcher/payload/windows_picker.py exists: %w", pickerModule, err)
	}
	setState("Opening desktop window", "Starting the native Windows WebView2 update and setup screen", 3)
	if err := startDesktopHost(dataDir, statusURL); err != nil {
		return false, err
	}

	// Every launch checks the latest stable release before the main app is opened.
	// If a newer version is found, a separate Windows installer replaces this
	// executable after the launcher exits and immediately relaunches the update.
	updateHandoff, updateErr := checkAndStageDesktopUpdate(dataDir, true)
	if updateErr != nil {
		logLine(dataDir, "Startup update check failed; continuing with the installed version: "+updateErr.Error())
		setState("Continuing startup", "The update check could not finish. The currently installed app will open normally.", 4)
	} else if updateHandoff {
		return true, nil
	}

	// Find usable local copies before downloading or extracting replacements.
	setState("Checking installed dependencies", "Checking saved settings, PATH, common install folders, and local fixed drives before installing missing tools", 4)
	detected := discoverDependencies(dataDir)

	pythonDir, err := ensurePython(dataDir)
	if err != nil {
		return false, err
	}
	ffmpegPath, ffprobePath, err := ensureFFmpeg(dataDir, pythonDir, detected["ffmpeg"], detected["ffprobe"])
	if err != nil {
		return false, err
	}
	detected["ffmpeg"], detected["ffprobe"] = ffmpegPath, ffprobePath

	bundled, err := installBundledTools(dataDir, detected)
	if err != nil {
		return false, err
	}
	detected["shaka"], detected["b2"] = bundled["shaka"], bundled["b2"]

	setState("Saving configuration", "Saving detected or installed executable paths so they are ready next time", 91)
	if err := ensureSettings(dataDir, detected); err != nil {
		return false, err
	}
	setState("Launching Media Studio", "Loading the application inside the native desktop window", 95)
	appURL, err := startMediaStudio(dataDir, pythonDir, statusURL)
	if err != nil {
		return false, err
	}
	state.Lock()
	state.AppURL = appURL
	state.Ready = true
	state.Stage = "Ready"
	state.Detail = "PressPlayAnime Media Studio is ready"
	state.Progress = 100
	state.Unlock()
	logLine(dataDir, "Media Studio loaded in the native desktop window at "+appURL)
	return false, nil
}

func waitForChildExit(done <-chan error, timeout time.Duration) (bool, error) {
	if done == nil {
		return true, nil
	}
	select {
	case err, ok := <-done:
		if !ok {
			return true, nil
		}
		return true, err
	case <-time.After(timeout):
		return false, nil
	}
}

func killWindowsProcessTree(dataDir, label string, cmd *exec.Cmd, done <-chan error, closeJob func(), grace time.Duration) bool {
	if cmd == nil || cmd.Process == nil {
		_, _ = waitForChildExit(done, grace)
		return true
	}
	if stopped, waitErr := waitForChildExit(done, grace); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited: "+waitErr.Error())
		}
		return true
	}
	logLine(dataDir, label+" did not exit gracefully; closing its Windows Job Object")
	if closeJob != nil {
		closeJob()
	}
	if stopped, waitErr := waitForChildExit(done, 4*time.Second); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited after Job Object cleanup: "+waitErr.Error())
		}
		return true
	}
	// A Job Object may be unavailable on a host that already belongs to a
	// restrictive parent job. Use taskkill against this exact child PID/tree
	// as a fallback; never search for or terminate processes by image name.
	pid := strconv.Itoa(cmd.Process.Pid)
	taskkillCtx, cancelTaskkill := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancelTaskkill()
	taskkill := exec.CommandContext(taskkillCtx, "taskkill.exe", "/PID", pid, "/T", "/F")
	taskkill.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	output, taskErr := taskkill.CombinedOutput()
	if taskErr != nil {
		logLine(dataDir, label+" taskkill fallback reported: "+taskErr.Error()+" "+tail(string(output), 1200))
	} else {
		logLine(dataDir, label+" process tree was terminated with taskkill /T /F")
	}
	if stopped, waitErr := waitForChildExit(done, 6*time.Second); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited after process-tree fallback: "+waitErr.Error())
		}
		return true
	}
	logLine(dataDir, label+" parent process still exists; issuing a final targeted process termination")
	_ = cmd.Process.Kill()
	if stopped, waitErr := waitForChildExit(done, 6*time.Second); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited after final termination: "+waitErr.Error())
		}
		return true
	}
	logLine(dataDir, "ERROR: "+label+" could not be confirmed stopped; leaving shutdown supervisor alive rather than releasing the single-instance guard")
	return false
}

func main() {
	if updateHelperInProgress() {
		messageBox(productName, "A verified PressPlayAnime update is being installed. Please launch the application again in a few moments.", 0x40)
		return
	}
	if runtime.GOARCH != "amd64" {
		messageBox(productName, "This build is for 64-bit Windows (x64).", 0x10)
		return
	}
	acquired, mutexErr := acquireLauncherInstanceMutex()
	if mutexErr != nil {
		messageBox(productName, "Could not check whether PressPlayAnime Media Studio is already running: "+mutexErr.Error(), 0x10)
		return
	}
	if !acquired {
		messageBox(productName, "PressPlayAnime Media Studio is already running. Check your existing PressPlayAnime desktop window before starting another copy. If that window is closed but the app does not exit, wait for its cleanup and then retry. No unrelated processes have been touched.", 0x40)
		return
	}
	defer closeLauncherInstanceMutex()
	dataDir, err := appDataDirectory()
	if err != nil {
		messageBox(productName, err.Error(), 0x10)
		return
	}
	state.Lock()
	state.DataDir = dataDir
	state.Unlock()
	if applyPendingDesktopUpdate(dataDir) {
		// The helper waits for this process to exit, replaces the executable,
		// and starts the updated launcher. Do not open the old version's UI.
		return
	}
	launcherControlToken, err = newInstanceID()
	if err != nil {
		messageBox(productName, "Could not create a private update-control token: "+err.Error(), 0x10)
		return
	}
	statusURL, err := startStatusServer(dataDir, launcherControlToken)
	if err != nil {
		messageBox(productName, "Could not start the local setup page: "+err.Error(), 0x10)
		return
	}
	updateHandoff, setupErr := setupAndLaunch(dataDir, statusURL)
	if updateHandoff {
		// The visible Windows installer waits for this launcher to exit, replaces
		// the executable, then starts the newly installed version.
		return
	}
	if err := setupErr; err != nil {
		logLine(dataDir, "SETUP ERROR: "+err.Error())
		setError(err)
		// Keep setup errors visible in the native window. If the WebView failed
		// before opening (for example, WebView2 Runtime is missing), show a
		// native error dialog instead of waiting for a window that does not exist.
		desktopMu.Lock()
		windowDone := desktopDone
		desktopMu.Unlock()
		windowUnavailable := windowDone == nil
		if windowDone != nil {
			select {
			case <-windowDone:
				windowUnavailable = true
			default:
			}
		}
		if windowUnavailable {
			messageBox(productName, err.Error()+"\n\nThe native window requires the Microsoft Edge WebView2 Evergreen Runtime. Install it from https://developer.microsoft.com/microsoft-edge/webview2/ if it is missing.\n\nReview desktop-host.log, desktop-host-python.log, and bootstrap.log in the application data folder.", 0x10)
		} else {
			time.Sleep(25 * time.Second)
		}
		backendMu.Lock()
		cmd, done := backendCmd, backendDone
		backendMu.Unlock()
		if done != nil {
			if stopped, waitErr := waitForChildExit(done, 3*time.Second); stopped {
				if waitErr != nil {
					logLine(dataDir, "Backend exited after startup failure: "+waitErr.Error())
				}
			} else {
				_ = killWindowsProcessTree(dataDir, "Media Studio backend after startup failure", cmd, done, closeBackendJob, 1*time.Second)
			}
		}
		desktopMu.Lock()
		hostCmd, hostDone := desktopCmd, desktopDone
		desktopMu.Unlock()
		if hostDone != nil {
			if stopped, hostErr := waitForChildExit(hostDone, 3*time.Second); stopped {
				if hostErr != nil {
					logLine(dataDir, "Native host exited after startup failure: "+hostErr.Error())
				}
			} else {
				_ = killWindowsProcessTree(dataDir, "Native desktop host after startup failure", hostCmd, hostDone, closeDesktopJob, 1*time.Second)
			}
		}
		closeBackendJob()
		closeDesktopJob()
		return
	}

	// Keep the native shutdown page visible until the backend reports that its
	// managed child processes have stopped. The backend/host are supervised
	// independently so an unavailable Job Object cannot leave this launcher
	// waiting forever and holding the singleton mutex.
	backendMu.Lock()
	backendCmdSnapshot, done := backendCmd, backendDone
	backendMu.Unlock()
	desktopMu.Lock()
	desktopCmdSnapshot, windowDone := desktopCmd, desktopDone
	desktopMu.Unlock()
	allChildrenStopped := true
	if done != nil && windowDone != nil {
		select {
		case waitErr, ok := <-done:
			if ok && waitErr != nil {
				logLine(dataDir, "Media Studio backend exited: "+waitErr.Error())
			}
			// Give the shutdown page/native host a moment to acknowledge the
			// completed process cleanup and close itself gracefully.
			if stopped, hostErr := waitForChildExit(windowDone, 6*time.Second); stopped {
				if hostErr != nil {
					logLine(dataDir, "Native desktop host exited: "+hostErr.Error())
				}
			} else {
				logLine(dataDir, "Native host did not close after backend completion; forcing only its own process tree")
				allChildrenStopped = killWindowsProcessTree(dataDir, "Native desktop host", desktopCmdSnapshot, windowDone, closeDesktopJob, 2*time.Second) && allChildrenStopped
			}
		case hostErr, ok := <-windowDone:
			if ok && hostErr != nil {
				logLine(dataDir, "Native desktop window exited unexpectedly: "+hostErr.Error())
			} else {
				logLine(dataDir, "Native desktop window closed; waiting for backend cleanup")
			}
			if stopped, backendErr := waitForChildExit(done, 12*time.Second); stopped {
				if backendErr != nil {
					logLine(dataDir, "Media Studio backend exited after the native window closed: "+backendErr.Error())
				}
			} else {
				logLine(dataDir, "Backend exceeded graceful shutdown window; forcing its owned process tree")
				allChildrenStopped = killWindowsProcessTree(dataDir, "Media Studio backend", backendCmdSnapshot, done, closeBackendJob, 2*time.Second) && allChildrenStopped
			}
		}
	} else if done != nil {
		if stopped, backendErr := waitForChildExit(done, 12*time.Second); stopped {
			if backendErr != nil {
				logLine(dataDir, "Media Studio backend exited: "+backendErr.Error())
			}
		} else {
			allChildrenStopped = killWindowsProcessTree(dataDir, "Media Studio backend", backendCmdSnapshot, done, closeBackendJob, 2*time.Second) && allChildrenStopped
		}
	} else if windowDone != nil {
		if stopped, hostErr := waitForChildExit(windowDone, 6*time.Second); stopped {
			if hostErr != nil {
				logLine(dataDir, "Native desktop host exited: "+hostErr.Error())
			}
		} else {
			allChildrenStopped = killWindowsProcessTree(dataDir, "Native desktop host", desktopCmdSnapshot, windowDone, closeDesktopJob, 2*time.Second) && allChildrenStopped
		}
	}
	closeBackendJob()
	closeDesktopJob()
	if !allChildrenStopped {
		messageBox(productName, "PressPlayAnime Media Studio could not confirm that every managed process has stopped. The update was not installed. Review application-startup.log and update.log in the application data folder before reopening.", 0x10)
		return
	}

	startPendingDesktopUpdateAfterShutdown(dataDir)
}
