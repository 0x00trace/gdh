/* gdh_windows_launch: starts Godot for Windows for gdh (windows.py), in place of Godot's console wrapper
   (Godot_v..._console.exe). Built by build.sh, which writes gdh_windows_launch.exe beside this file.

   Usage: gdh_windows_launch.exe GODOT.exe [ARGUMENTS...]

   Like Godot's wrapper, it's a console program, so stopping its process from WSL stops it, and it starts Godot in a
   job that ends every process in it when the launcher ends: stopping the launcher stops Godot and whatever the game
   started. Unlike the wrapper, it waits for Godot alone, not for every process the game started, and returns Godot's
   exit code: a game that quits has ended, as on Linux, and what it started stops with it. With GDH_KEEP_CHILDREN=1
   (gdh live start --keep-children) it waits for those too. */
#include <windows.h>

/* The command line after its first argument (this program), as Windows gave it. */
static LPWSTR after_first_argument(LPWSTR line) {
    BOOL quoted = FALSE;
    for (; *line; line++) {
        if (*line == L'"') quoted = !quoted;
        else if (!quoted && (*line == L' ' || *line == L'\t')) break;
    }
    while (*line == L' ' || *line == L'\t') line++;
    return line;
}

static void say(const char *text) {
    DWORD written;
    WriteFile(GetStdHandle(STD_ERROR_HANDLE), text, lstrlenA(text), &written, NULL);
}

/* An exit code that is a Windows exception's (0xC0000005, an access violation) means Godot crashed: WSL sees only its
   low byte (5), which a game could exit with too, so the launcher says so in the log, where gdh finds it. */
static void say_if_crashed(DWORD code) {
    if ((code & 0xF0000000) != 0xC0000000) return;
    char text[] = "gdh_windows_launch: Godot crashed (Windows exception 0x00000000)\n";
    char *digit = text + lstrlenA(text) - 3;  /* (the last of the eight) */
    for (int i = 0; i < 8; i++, code >>= 4) *digit-- = "0123456789ABCDEF"[code & 0xF];
    say(text);
}

int main(void) {
    LPWSTR command = after_first_argument(GetCommandLineW());
    if (!*command) {
        say("usage: gdh_windows_launch.exe GODOT.exe [ARGUMENTS...]\n");
        return 2;
    }
    /* No dialog for a crash or a missing disk: Godot, and what it starts, inherit this, so a game that crashes ends
       with its exit code rather than wait behind Windows Error Reporting's window on the user's desktop. */
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    HANDLE job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    ZeroMemory(&limits, sizeof(limits));
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job || !SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        say("gdh_windows_launch: can't make a job for Godot\n");
        return 3;
    }
    HANDLE port = NULL;
    WCHAR keep[8];
    BOOL keep_children = GetEnvironmentVariableW(L"GDH_KEEP_CHILDREN", keep, 8) == 1 && keep[0] == L'1';
    if (keep_children) {
        JOBOBJECT_ASSOCIATE_COMPLETION_PORT link;
        port = CreateIoCompletionPort(INVALID_HANDLE_VALUE, NULL, 0, 1);
        link.CompletionKey = job;
        link.CompletionPort = port;
        if (!port || !SetInformationJobObject(job, JobObjectAssociateCompletionPortInformation, &link, sizeof(link))) {
            say("gdh_windows_launch: can't watch Godot's job\n");
            return 3;
        }
    }
    STARTUPINFOW startup;
    ZeroMemory(&startup, sizeof(startup));
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    PROCESS_INFORMATION godot;
    ZeroMemory(&godot, sizeof(godot));
    /* Suspended until it's in the job, so nothing it starts escapes it. */
    if (!CreateProcessW(NULL, command, NULL, NULL, TRUE, CREATE_SUSPENDED, NULL, NULL, &startup, &godot)) {
        say("gdh_windows_launch: can't start Godot\n");
        return 4;
    }
    if (!AssignProcessToJobObject(job, godot.hProcess)) {
        TerminateProcess(godot.hProcess, 1);
        say("gdh_windows_launch: can't put Godot in its job\n");
        return 3;
    }
    ResumeThread(godot.hThread);
    CloseHandle(godot.hThread);
    WaitForSingleObject(godot.hProcess, INFINITE);
    if (keep_children) {
        DWORD code;
        ULONG_PTR key;
        LPOVERLAPPED overlapped;
        while (GetQueuedCompletionStatus(port, &code, &key, &overlapped, INFINITE)) {
            if ((HANDLE)key == job && code == JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO) break;
        }
    }
    DWORD exit_code = 1;
    GetExitCodeProcess(godot.hProcess, &exit_code);
    say_if_crashed(exit_code);
    CloseHandle(job);  /* (ends whatever is left in it) */
    return (int)exit_code;
}
