// Embed the selected Python runtime so Launch Services registers the real app bundle.
#include <Python.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static void parent(char *path) {
    char *slash = strrchr(path, '/');
    if (slash) *slash = '\0';
}

static void path_join(char *output, size_t capacity, const char *base, const char *suffix) {
    if (snprintf(output, capacity, "%s/%s", base, suffix) >= (int)capacity) exit(1);
}

int main(void) {
    char executable[PATH_MAX], contents[PATH_MAX], root[PATH_MAX], runtime[PATH_MAX];
    char python[PATH_MAX], script[PATH_MAX], vendor[PATH_MAX], location[PATH_MAX];
    uint32_t length = sizeof executable;
    if (_NSGetExecutablePath(executable, &length)) return 1;
    if (!realpath(executable, contents)) return 1;
    parent(contents);
    parent(contents);
    const char *override = getenv("QWEN_READER_ROOT");
    if (override) snprintf(root, sizeof root, "%s", override);
    else { strcpy(root, contents); parent(root); parent(root); parent(root); }
    path_join(runtime, sizeof runtime, root, ".runtime");
    mkdir(runtime, 0700);
    path_join(location, sizeof location, runtime, "app.log");
    freopen(location, "a", stdout);
    freopen(location, "a", stderr);
    const char *python_override = getenv("QWEN_TTS_PYTHON");
    if (python_override) snprintf(python, sizeof python, "%s", python_override);
    else {
        path_join(location, sizeof location, runtime, "python-path");
        FILE *file = fopen(location, "r");
        if (file) {
            if (!fgets(python, sizeof python, file)) return 1;
            fclose(file);
            python[strcspn(python, "\r\n")] = '\0';
        } else path_join(python, sizeof python, getenv("HOME"), "qwen-tts-env/bin/python");
    }
    if (access(python, X_OK)) { fprintf(stderr, "Python executable missing: %s\n", python); return 1; }
    path_join(script, sizeof script, contents, "Resources/src/app.py");
    path_join(vendor, sizeof vendor, runtime, "vendor");
    setenv("QWEN_READER_ROOT", root, 1);
    setenv("PYTHONPATH", vendor, 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("HF_HUB_OFFLINE", "1", 1);
    setenv("TRANSFORMERS_OFFLINE", "1", 1);
    setenv("HF_HUB_DISABLE_TELEMETRY", "1", 1);
    path_join(location, sizeof location, runtime, "cache");
    setenv("XDG_CACHE_HOME", location, 1);
    path_join(location, sizeof location, runtime, "huggingface");
    setenv("HF_HOME", location, 1);
    chdir(root);
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.write_bytecode = 0;
    config.buffered_stdio = 0;
    PyStatus status = PyConfig_SetBytesString(&config, &config.program_name, python);
    if (!PyStatus_Exception(status)) status = PyConfig_SetBytesString(&config, &config.executable, python);
    char *args[] = {python, script};
    if (!PyStatus_Exception(status)) status = PyConfig_SetBytesArgv(&config, 2, args);
    if (!PyStatus_Exception(status)) status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
    return Py_RunMain();
}
