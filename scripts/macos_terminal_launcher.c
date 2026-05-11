#include <mach-o/dyld.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static bool dirname_in_place(char *path) {
    char *slash = strrchr(path, '/');
    if (slash == NULL) {
        return false;
    }
    if (slash == path) {
        slash[1] = '\0';
    } else {
        *slash = '\0';
    }
    return true;
}

int main(int argc, char **argv) {
    char launcher_path[PATH_MAX];
    uint32_t size = sizeof(launcher_path);
    if (_NSGetExecutablePath(launcher_path, &size) != 0) {
        fprintf(stderr, "Executable path is too long.\n");
        return 1;
    }

    char macos_dir[PATH_MAX];
    if (realpath(launcher_path, macos_dir) == NULL) {
        perror("realpath");
        return 1;
    }
    if (!dirname_in_place(macos_dir)) {
        fprintf(stderr, "Unable to determine bundle MacOS directory.\n");
        return 1;
    }

    char script_path[PATH_MAX];
    char binary_path[PATH_MAX];
    snprintf(script_path, sizeof(script_path), "%s/ObjCObfuscator.app.sh", macos_dir);
    snprintf(binary_path, sizeof(binary_path), "%s/ObjCObfuscator.app", macos_dir);

    if (!isatty(STDOUT_FILENO)) {
        execlp("open", "open", "-a", "Terminal", script_path, (char *)NULL);
        perror("open Terminal");
        return 1;
    }

    if (chdir(macos_dir) != 0) {
        perror("chdir");
        return 1;
    }

    char **child_argv = calloc((size_t)argc + 1, sizeof(char *));
    if (child_argv == NULL) {
        perror("calloc");
        return 1;
    }
    child_argv[0] = binary_path;
    for (int i = 1; i < argc; i++) {
        child_argv[i] = argv[i];
    }
    child_argv[argc] = NULL;

    execv(binary_path, child_argv);
    perror("execv");
    free(child_argv);
    return 1;
}
