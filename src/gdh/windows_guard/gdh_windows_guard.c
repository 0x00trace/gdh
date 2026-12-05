/* gdh_windows_guard: a GDExtension that gdh puts into the Windows copy of a project it runs with --display windows
   (windows.py), never into the project itself. Built by build.sh, which writes gdh_windows_guard.dll beside this file.

   Godot for Windows reaches the user's own desktop in ways no project setting or script turns off. When Godot loads
   this library, it points the imports of Godot's executable that do so at stand-ins, so a game gdh runs keeps to
   itself, as it does on an X display of gdh's own on Linux:

   - The window never shows (ShowWindow, WS_VISIBLE, SWP_SHOWWINDOW) and never activates (SWP_NOACTIVATE,
     SetForegroundWindow, SetFocus, AttachThreadInput, FlashWindowEx). Godot is told once that its first window is
     active, so the game has the focus it has on Linux, and warping the mouse works. The window can be larger than
     the user's monitors, as gdh's --resolution asks (Windows keeps one within them unless told otherwise).
   - The mouse is a virtual one that only the game sees: it starts at the middle of the window, and ClipCursor,
     SetCapture and SetCursor do nothing. The keyboard reads as nothing pressed (GetAsyncKeyState, GetKeyState,
     GetKeyboardState), since the game's keys come from gdh, and SendInput sends nothing.
   - The clipboard is the game's own, in memory, and reading the screen (DisplayServer.screen_get_image and
     screen_get_pixel) reads black, never the user's other windows.
   - Message boxes, dialogs, popup menus, file dialogs, tray icons, beeps and opening files or links in other programs
     are written to stderr ("GODOT ALERT (...)"), or refused, and never shown.

   If Godot's executable doesn't import one of the calls that show the window or move the cursor by name, the guard
   can't stand in for it, and it stops Godot at once (exit code 70) rather than let the game reach the desktop. Once
   it has, it sets GDH_WINDOWS_GUARD=1 in Godot's environment, which gdh's harness checks before it runs anything.

   build.sh builds it a second time as wintab32.dll (GDH_WINTAB), for gdh export --smoke of a Windows build
   (windows_smoke.py). An exported game holds no GDExtension of gdh's, but Godot's display server loads wintab32.dll,
   the Wacom tablet API, from the game's folder first, before it registers its window class or makes a window: gdh
   puts this copy beside its copy of the build, and the build itself stays as it was exported. It has none of the
   tablet API, so Godot goes on without it. */
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <commctrl.h>
#include <shellapi.h>
#include <objbase.h>

static POINT cursor = {0, 0};
static BOOL activated = FALSE;

static void say(const char *text) {
    DWORD written;
    WriteFile(GetStdHandle(STD_ERROR_HANDLE), text, lstrlenA(text), &written, NULL);
}

static void say_wide(const wchar_t *text) {
    char buffer[4096];
    if (!text || IS_INTRESOURCE(text)) return;
    int n = WideCharToMultiByte(CP_UTF8, 0, text, -1, buffer, sizeof(buffer), NULL, NULL);
    DWORD written;
    if (n > 1) WriteFile(GetStdHandle(STD_ERROR_HANDLE), buffer, (DWORD)(n - 1), &written, NULL);
}

static void alert(const char *what, const wchar_t *title, const wchar_t *text) {
    say("GODOT ALERT (");
    say(what);
    say("): ");
    say_wide(title);
    say(": ");
    say_wide(text);
    say("\n");
}

/* The window. */

static HWND (WINAPI *real_CreateWindowExW)(DWORD, LPCWSTR, LPCWSTR, DWORD, int, int, int, int, HWND, HMENU, HINSTANCE,
                                           LPVOID);
static BOOL (WINAPI *real_SetWindowPos)(HWND, HWND, int, int, int, int, UINT);
static LONG_PTR (WINAPI *real_SetWindowLongPtrW)(HWND, int, LONG_PTR);
static LONG_PTR (WINAPI *real_SetWindowLongPtrA)(HWND, int, LONG_PTR);

static BOOL named(LPCWSTR name, const wchar_t *as) { return name && !IS_INTRESOURCE(name) && lstrcmpW(name, as) == 0; }

/* Godot's window procedure for its "Engine" windows, which guard_WndProc wraps. */
static WNDPROC godot_proc;
static ATOM (WINAPI *real_RegisterClassExW)(const WNDCLASSEXW *);

/* Windows keeps a window within the monitors (WM_GETMINMAXINFO's largest size) unless its procedure says otherwise.
   A game's own largest size (Window.max_size) stays; the default is lifted, so --resolution 3840x2160 is that size on
   a 2560x1440 monitor too. */
static LRESULT CALLBACK guard_WndProc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message != WM_GETMINMAXINFO) return CallWindowProcW(godot_proc, window, message, wparam, lparam);
    MINMAXINFO *info = (MINMAXINFO *)lparam;
    POINT before = info->ptMaxTrackSize;
    LRESULT result = CallWindowProcW(godot_proc, window, message, wparam, lparam);
    if (info->ptMaxTrackSize.x == before.x && info->ptMaxTrackSize.y == before.y) {
        info->ptMaxTrackSize.x = 16384;
        info->ptMaxTrackSize.y = 16384;
    }
    return result;
}

static ATOM WINAPI guard_RegisterClassExW(const WNDCLASSEXW *cls) {
    if (!cls || !named(cls->lpszClassName, L"Engine") || godot_proc) return real_RegisterClassExW(cls);
    WNDCLASSEXW wrapped = *cls;
    godot_proc = cls->lpfnWndProc;
    wrapped.lpfnWndProc = guard_WndProc;
    return real_RegisterClassExW(&wrapped);
}

static HWND WINAPI guard_CreateWindowExW(DWORD ex, LPCWSTR cls, LPCWSTR title, DWORD style, int x, int y, int w, int h,
                                         HWND parent, HMENU menu, HINSTANCE instance, LPVOID param) {
    HWND window = real_CreateWindowExW(ex, cls, title, style & ~WS_VISIBLE, x, y, w, h, parent, menu, instance, param);
    if (window && !activated && named(cls, L"Engine")) {
        activated = TRUE;
        RECT client;
        if (GetClientRect(window, &client)) {
            cursor.x = client.right / 2;
            cursor.y = client.bottom / 2;
            ClientToScreen(window, &cursor);
        }
        /* Godot keeps the focus it's told of (WM_ACTIVATE); Windows never activates the window itself. */
        PostMessageW(window, WM_ACTIVATE, WA_ACTIVE, 0);
    }
    return window;
}

static BOOL WINAPI guard_SetWindowPos(HWND window, HWND after, int x, int y, int w, int h, UINT flags) {
    return real_SetWindowPos(window, after, x, y, w, h, (flags | SWP_NOACTIVATE) & ~SWP_SHOWWINDOW);
}

static LONG_PTR WINAPI guard_SetWindowLongPtrW(HWND window, int index, LONG_PTR value) {
    return real_SetWindowLongPtrW(window, index, index == GWL_STYLE ? value & ~(LONG_PTR)WS_VISIBLE : value);
}

static LONG_PTR WINAPI guard_SetWindowLongPtrA(HWND window, int index, LONG_PTR value) {
    return real_SetWindowLongPtrA(window, index, index == GWL_STYLE ? value & ~(LONG_PTR)WS_VISIBLE : value);
}

static BOOL WINAPI guard_ShowWindow(HWND window, int how) { (void)window; (void)how; return FALSE; }
static BOOL WINAPI guard_SetForegroundWindow(HWND window) { (void)window; return TRUE; }
static HWND WINAPI guard_SetFocus(HWND window) { (void)window; return NULL; }
static BOOL WINAPI guard_AttachThreadInput(DWORD from, DWORD to, BOOL attach) { (void)from; (void)to; (void)attach; return TRUE; }
static BOOL WINAPI guard_FlashWindowEx(PFLASHWINFO info) { (void)info; return FALSE; }

/* The mouse and keyboard. */

static BOOL WINAPI guard_ClipCursor(const RECT *rect) { (void)rect; return TRUE; }
static BOOL WINAPI guard_SetCursorPos(int x, int y) { cursor.x = x; cursor.y = y; return TRUE; }
static BOOL WINAPI guard_GetCursorPos(LPPOINT point) { if (!point) return FALSE; *point = cursor; return TRUE; }
static HWND WINAPI guard_SetCapture(HWND window) { (void)window; return NULL; }
static HCURSOR WINAPI guard_SetCursor(HCURSOR shape) { (void)shape; return NULL; }
static SHORT WINAPI guard_GetAsyncKeyState(int key) { (void)key; return 0; }
static SHORT WINAPI guard_GetKeyState(int key) { (void)key; return 0; }
static BOOL WINAPI guard_GetKeyboardState(PBYTE state) { if (!state) return FALSE; ZeroMemory(state, 256); return TRUE; }
static UINT WINAPI guard_SendInput(UINT count, LPINPUT inputs, int size) { (void)count; (void)inputs; (void)size; return 0; }

/* Reading the screen: Godot copies from the whole screen's device context (GetDC(NULL)), which shows the user's
   windows. Those contexts are kept here, and copying from one gives black. Other uses (its DPI) are left alone. */

#define SCREEN_DCS 16
static HDC screen_dcs[SCREEN_DCS];
static HDC (WINAPI *real_GetDC)(HWND);
static int (WINAPI *real_ReleaseDC)(HWND, HDC);
static BOOL (WINAPI *real_BitBlt)(HDC, int, int, int, int, HDC, int, int, DWORD);
static COLORREF (WINAPI *real_GetPixel)(HDC, int, int);

static BOOL is_screen_dc(HDC dc) {
    for (int i = 0; i < SCREEN_DCS; i++) {
        if (dc && screen_dcs[i] == dc) return TRUE;
    }
    return FALSE;
}

static HDC WINAPI guard_GetDC(HWND window) {
    HDC dc = real_GetDC(window);
    if (dc && !window) {
        for (int i = 0; i < SCREEN_DCS; i++) {
            if (!screen_dcs[i]) {
                screen_dcs[i] = dc;
                break;
            }
        }
    }
    return dc;
}

static int WINAPI guard_ReleaseDC(HWND window, HDC dc) {
    for (int i = 0; i < SCREEN_DCS; i++) {
        if (screen_dcs[i] == dc) screen_dcs[i] = NULL;
    }
    return real_ReleaseDC(window, dc);
}

static BOOL WINAPI guard_BitBlt(HDC to, int x, int y, int w, int h, HDC from, int from_x, int from_y, DWORD op) {
    if (is_screen_dc(from)) return PatBlt(to, x, y, w, h, BLACKNESS);
    return real_BitBlt(to, x, y, w, h, from, from_x, from_y, op);
}

static COLORREF WINAPI guard_GetPixel(HDC dc, int x, int y) {
    return is_screen_dc(dc) ? RGB(0, 0, 0) : real_GetPixel(dc, x, y);
}

/* The clipboard: each format's data, as SetClipboardData took it. */

#define FORMATS 16
static struct { UINT format; HANDLE data; } clipboard[FORMATS];

static BOOL WINAPI guard_OpenClipboard(HWND owner) { (void)owner; return TRUE; }
static BOOL WINAPI guard_CloseClipboard(void) { return TRUE; }

static BOOL WINAPI guard_EmptyClipboard(void) {
    for (int i = 0; i < FORMATS; i++) {
        if (clipboard[i].data) GlobalFree(clipboard[i].data);
        clipboard[i].format = 0;
        clipboard[i].data = NULL;
    }
    return TRUE;
}

static HANDLE WINAPI guard_SetClipboardData(UINT format, HANDLE data) {
    int free_slot = -1;
    for (int i = 0; i < FORMATS; i++) {
        if (clipboard[i].format == format) {
            if (clipboard[i].data && clipboard[i].data != data) GlobalFree(clipboard[i].data);
            clipboard[i].data = data;
            return data;
        }
        if (free_slot < 0 && clipboard[i].format == 0) free_slot = i;
    }
    if (free_slot < 0) return NULL;
    clipboard[free_slot].format = format;
    clipboard[free_slot].data = data;
    return data;
}

static HANDLE WINAPI guard_GetClipboardData(UINT format) {
    for (int i = 0; i < FORMATS; i++) {
        if (clipboard[i].format == format) return clipboard[i].data;
    }
    return NULL;
}

static BOOL WINAPI guard_IsClipboardFormatAvailable(UINT format) { return guard_GetClipboardData(format) != NULL; }

/* What would wait for the user, or show outside the game. */

static int WINAPI guard_MessageBoxW(HWND window, LPCWSTR text, LPCWSTR caption, UINT type) {
    (void)window; (void)type;
    alert("MessageBoxW", caption, text);
    return IDOK;
}

static INT_PTR WINAPI guard_DialogBoxIndirectParamW(HINSTANCE instance, LPCDLGTEMPLATEW dialog, HWND parent,
                                                    DLGPROC procedure, LPARAM param) {
    (void)instance; (void)dialog; (void)parent; (void)procedure; (void)param;
    alert("DialogBoxIndirectParamW", L"input dialog", L"answered Cancel");
    return IDCANCEL;
}

static HRESULT WINAPI guard_TaskDialogIndirect(const TASKDIALOGCONFIG *config, int *button, int *radio, BOOL *checked) {
    (void)button; (void)radio; (void)checked;
    alert("TaskDialogIndirect", config ? config->pszWindowTitle : NULL, config ? config->pszContent : NULL);
    return E_FAIL;
}

static BOOL WINAPI guard_TrackPopupMenuEx(HMENU menu, UINT flags, int x, int y, HWND window, LPTPMPARAMS params) {
    (void)menu; (void)flags; (void)x; (void)y; (void)window; (void)params;
    alert("TrackPopupMenuEx", L"popup menu", L"answered nothing");
    return 0;
}

static BOOL WINAPI guard_MessageBeep(UINT type) { (void)type; return TRUE; }
static BOOL WINAPI guard_Shell_NotifyIconW(DWORD message, PNOTIFYICONDATAW data) { (void)message; (void)data; return TRUE; }

static HINSTANCE WINAPI guard_ShellExecuteW(HWND window, LPCWSTR verb, LPCWSTR file, LPCWSTR parameters, LPCWSTR folder,
                                            INT show) {
    (void)window; (void)parameters; (void)folder; (void)show;
    alert("ShellExecuteW", verb ? verb : L"open", file);
    return (HINSTANCE)(INT_PTR)33;  /* (over 32: done) */
}

/* Godot's native file dialogs are COM objects, shown with no owner window if they have none. */
static const CLSID FILE_OPEN_DIALOG = {0xDC1C5A9C, 0xE88A, 0x4DDE, {0xA5, 0xA1, 0x60, 0xF8, 0x2A, 0x20, 0xAE, 0xF7}};
static const CLSID FILE_SAVE_DIALOG = {0xC0B4E2F3, 0xBA21, 0x4773, {0x8D, 0xBA, 0x33, 0x5E, 0xC9, 0x46, 0xEB, 0x8B}};
static HRESULT (WINAPI *real_CoCreateInstance)(REFCLSID, LPUNKNOWN, DWORD, REFIID, LPVOID *);

static HRESULT WINAPI guard_CoCreateInstance(REFCLSID cls, LPUNKNOWN outer, DWORD context, REFIID iid, LPVOID *out) {
    if (IsEqualCLSID(cls, &FILE_OPEN_DIALOG) || IsEqualCLSID(cls, &FILE_SAVE_DIALOG)) {
        alert("file dialog", L"native file dialog", L"not shown under gdh");
        if (out) *out = NULL;
        return REGDB_E_CLASSNOTREG;
    }
    return real_CoCreateInstance(cls, outer, context, iid, out);
}

static FARPROC (WINAPI *real_GetProcAddress)(HMODULE, LPCSTR);

/* Godot finds TaskDialogIndirect (OS.alert's sibling, DisplayServer.dialog_show) by name at run time. */
static FARPROC WINAPI guard_GetProcAddress(HMODULE module, LPCSTR name) {
    if (name && !IS_INTRESOURCE(name) && lstrcmpA(name, "TaskDialogIndirect") == 0) {
        return (FARPROC)(void *)guard_TaskDialogIndirect;
    }
    return real_GetProcAddress(module, name);
}

static const struct { const char *name; void *with; void **original; } STAND_INS[] = {
    {"RegisterClassExW", (void *)guard_RegisterClassExW, (void **)&real_RegisterClassExW},
    {"CreateWindowExW", (void *)guard_CreateWindowExW, (void **)&real_CreateWindowExW},
    {"SetWindowPos", (void *)guard_SetWindowPos, (void **)&real_SetWindowPos},
    {"SetWindowLongPtrW", (void *)guard_SetWindowLongPtrW, (void **)&real_SetWindowLongPtrW},
    {"SetWindowLongPtrA", (void *)guard_SetWindowLongPtrA, (void **)&real_SetWindowLongPtrA},
    {"ShowWindow", (void *)guard_ShowWindow, NULL},
    {"SetForegroundWindow", (void *)guard_SetForegroundWindow, NULL},
    {"SetFocus", (void *)guard_SetFocus, NULL},
    {"AttachThreadInput", (void *)guard_AttachThreadInput, NULL},
    {"FlashWindowEx", (void *)guard_FlashWindowEx, NULL},
    {"ClipCursor", (void *)guard_ClipCursor, NULL},
    {"SetCursorPos", (void *)guard_SetCursorPos, NULL},
    {"GetCursorPos", (void *)guard_GetCursorPos, NULL},
    {"SetCapture", (void *)guard_SetCapture, NULL},
    {"SetCursor", (void *)guard_SetCursor, NULL},
    {"GetAsyncKeyState", (void *)guard_GetAsyncKeyState, NULL},
    {"GetKeyState", (void *)guard_GetKeyState, NULL},
    {"GetKeyboardState", (void *)guard_GetKeyboardState, NULL},
    {"SendInput", (void *)guard_SendInput, NULL},
    {"OpenClipboard", (void *)guard_OpenClipboard, NULL},
    {"CloseClipboard", (void *)guard_CloseClipboard, NULL},
    {"EmptyClipboard", (void *)guard_EmptyClipboard, NULL},
    {"SetClipboardData", (void *)guard_SetClipboardData, NULL},
    {"GetClipboardData", (void *)guard_GetClipboardData, NULL},
    {"IsClipboardFormatAvailable", (void *)guard_IsClipboardFormatAvailable, NULL},
    {"MessageBoxW", (void *)guard_MessageBoxW, NULL},
    {"DialogBoxIndirectParamW", (void *)guard_DialogBoxIndirectParamW, NULL},
    {"TrackPopupMenuEx", (void *)guard_TrackPopupMenuEx, NULL},
    {"MessageBeep", (void *)guard_MessageBeep, NULL},
    {"Shell_NotifyIconW", (void *)guard_Shell_NotifyIconW, NULL},
    {"ShellExecuteW", (void *)guard_ShellExecuteW, NULL},
    {"GetProcAddress", (void *)guard_GetProcAddress, (void **)&real_GetProcAddress},
    {"CoCreateInstance", (void *)guard_CoCreateInstance, (void **)&real_CoCreateInstance},
    {"GetDC", (void *)guard_GetDC, (void **)&real_GetDC},
    {"ReleaseDC", (void *)guard_ReleaseDC, (void **)&real_ReleaseDC},
    {"BitBlt", (void *)guard_BitBlt, (void **)&real_BitBlt},
    {"GetPixel", (void *)guard_GetPixel, (void **)&real_GetPixel},
};
#define STAND_IN_COUNT (sizeof(STAND_INS) / sizeof(STAND_INS[0]))

/* Without a stand-in for each of these, the game's window could show or the user's cursor move: Godot doesn't start. */
static const char *ESSENTIAL[] = {"RegisterClassExW", "CreateWindowExW", "ShowWindow", "SetWindowPos", "ClipCursor",
                                  "SetCursorPos", "GetCursorPos", "SetCapture", "SetForegroundWindow", "SetFocus"};
static BOOL replaced_name[STAND_IN_COUNT];

/* Points the module's imports named in STAND_INS, from whichever DLL, at the stand-ins, keeping the first original of
   each that calls through. Returns how many it replaced. */
static int guard_module(HMODULE module) {
    BYTE *base = (BYTE *)module;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    int replaced = 0;
    if (!dir.VirtualAddress) return 0;
    for (IMAGE_IMPORT_DESCRIPTOR *imp = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress); imp->Name; imp++) {
        /* The names are in OriginalFirstThunk; without it, FirstThunk already holds addresses and no names. */
        if (!imp->OriginalFirstThunk) continue;
        IMAGE_THUNK_DATA *names = (IMAGE_THUNK_DATA *)(base + imp->OriginalFirstThunk);
        IMAGE_THUNK_DATA *slots = (IMAGE_THUNK_DATA *)(base + imp->FirstThunk);
        for (; names->u1.AddressOfData; names++, slots++) {
            if (IMAGE_SNAP_BY_ORDINAL(names->u1.Ordinal)) continue;
            const char *name = (const char *)((IMAGE_IMPORT_BY_NAME *)(base + names->u1.AddressOfData))->Name;
            for (unsigned i = 0; i < STAND_IN_COUNT; i++) {
                if (lstrcmpA(name, STAND_INS[i].name) != 0) continue;
                if ((void *)slots->u1.Function == STAND_INS[i].with) {
                    replaced_name[i] = TRUE;
                    break;
                }
                DWORD old;
                if (VirtualProtect(&slots->u1.Function, sizeof(slots->u1.Function), PAGE_READWRITE, &old)) {
                    if (STAND_INS[i].original && !*STAND_INS[i].original) *STAND_INS[i].original = (void *)slots->u1.Function;
                    slots->u1.Function = (ULONG_PTR)STAND_INS[i].with;
                    VirtualProtect(&slots->u1.Function, sizeof(slots->u1.Function), old, &old);
                    replaced_name[i] = TRUE;
                    replaced++;
                }
                break;
            }
        }
    }
    return replaced;
}

/* Points Godot's imports at the stand-ins. FALSE, having said why, when one that keeps the game off the desktop
   can't be. */
static BOOL guard_start(void) {
    /* Pinned: the stand-ins stay in place until Godot exits, so this library must too, even if Godot unloads it. */
    HMODULE self;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_PIN,
                       (LPCWSTR)(void *)guard_start, &self);
    guard_module(GetModuleHandleW(NULL));
    for (unsigned e = 0; e < sizeof(ESSENTIAL) / sizeof(ESSENTIAL[0]); e++) {
        BOOL found = FALSE;
        for (unsigned i = 0; i < STAND_IN_COUNT; i++) {
            if (lstrcmpA(ESSENTIAL[e], STAND_INS[i].name) == 0) found = replaced_name[i];
        }
        if (!found) {
            say("gdh_windows_guard: this Godot doesn't import ");
            say(ESSENTIAL[e]);
            say(" by name, so gdh can't keep the game off the desktop. Stopping Godot.\n");
            return FALSE;
        }
    }
    SetEnvironmentVariableW(L"GDH_WINDOWS_GUARD", L"1");
    return TRUE;
}

#ifdef GDH_WINTAB
/* wintab32.dll, beside an exported game: Godot loads it as it starts its display server. */
BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, LPVOID reserved);

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, LPVOID reserved) {
    (void)instance; (void)reserved;
    if (reason != DLL_PROCESS_ATTACH) return TRUE;
    if (!guard_start()) TerminateProcess(GetCurrentProcess(), 70);
    /* gdh checks the game's log for this: without it, the window may have shown. */
    say("gdh_windows_guard: keeping the game off the desktop\n");
    return TRUE;
}
#else
/* GDExtension's entry point, declared here rather than from gdextension_interface.h: this library registers nothing. */
typedef struct {
    int minimum_initialization_level;
    void *userdata;
    void (*initialize)(void *userdata, int level);
    void (*deinitialize)(void *userdata, int level);
} Initialization;

static void nothing(void *userdata, int level) { (void)userdata; (void)level; }

__declspec(dllexport) unsigned char gdh_windows_guard_init(void *get_proc_address, void *library, Initialization *init);

__declspec(dllexport) unsigned char gdh_windows_guard_init(void *get_proc_address, void *library, Initialization *init) {
    (void)get_proc_address; (void)library;
    if (!guard_start()) ExitProcess(70);
    init->minimum_initialization_level = 0;
    init->userdata = NULL;
    init->initialize = nothing;
    init->deinitialize = nothing;
    return 1;
}
#endif
