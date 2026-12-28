// SPDX-License-Identifier: GPL-3.0-only
//
// Drives gSlapper's real argument parser and Wayland event handlers. The
// wl_proxy functions below replace libwayland-client, so no compositor is used.
// Built with QSW_STOCK, the same cases run against unpatched gSlapper.

#include <stdarg.h>
#include <sys/stat.h>
#include <sys/wait.h>

#define main gslapper_program_main
#include "main.c"
#undef main

#define CHECK(condition)                                                   \
    do {                                                                   \
        if (!(condition)) {                                                \
            fprintf(stderr, "line %d: %s\n", __LINE__, #condition);        \
            exit(EXIT_FAILURE);                                            \
        }                                                                  \
    } while (0)

static int binds, surfaces, requests;
static struct wl_state state;

struct wl_proxy *wl_proxy_marshal_flags(struct wl_proxy *proxy, uint32_t opcode,
        const struct wl_interface *interface, uint32_t version, uint32_t flags, ...) {
    (void)proxy, (void)opcode, (void)version, (void)flags;
    static char objects[256];
    static size_t used;

    requests++;
    if (!interface)
        return NULL;
    // The generated header and the player each see the interface under its protocol name
    if (strcmp(interface->name, "wl_output") == 0)
        binds++;
    if (strcmp(interface->name, "zwlr_layer_surface_v1") == 0)
        surfaces++;
    CHECK(used < sizeof(objects));
    return (struct wl_proxy *)&objects[used++];
}

int wl_proxy_add_listener(struct wl_proxy *proxy, void (**implementation)(void), void *data) {
    (void)proxy, (void)implementation, (void)data;
    return 0;
}

void wl_proxy_destroy(struct wl_proxy *proxy) {
    (void)proxy;
}

uint32_t wl_proxy_get_version(struct wl_proxy *proxy) {
    (void)proxy;
    return 4;
}

static void parse(int argc, char **argv) {
    wl_list_init(&state.outputs);
    global_state = &state;
    parse_command_line(argc, argv, &state);
}

static void launch(char *selector) {
    char *argv[] = {"gslapper-qsw", "--qsw-exact", selector, "/video.mp4", NULL};
    parse(4, argv);
    handle_global(&state, NULL, 1, "wl_compositor", 4);
    handle_global(&state, NULL, 2, "zwlr_layer_shell_v1", 4);
}

static struct display_output *find_output(uint32_t id) {
    struct display_output *output;
    wl_list_for_each(output, &state.outputs, link) {
        if (output->wl_name == id)
            return output;
    }
    return NULL;
}

static void announce(uint32_t id, const char *name, const char *description) {
    struct display_output *output = find_output(id);
    if (!output)
        return;
    if (name)
        output_name(output, NULL, name);
    if (description)
        output_description(output, NULL, description);
    output_done(output, NULL);
}

static void connect_output(uint32_t id, const char *name, const char *description) {
    handle_global(&state, NULL, id, "wl_output", 4);
    announce(id, name, description);
}

static void overlap(void) {
    launch("eDP-1");
    connect_output(10, "DP-1", NULL);
    CHECK(surfaces == 0);
    connect_output(11, "eDP-1", NULL);
    CHECK(surfaces == 1);
    // Docking later must not add a surface either
    connect_output(12, "DP-1", NULL);
    CHECK(surfaces == 1);
}

static void longer_selector(void) {
    launch("DP-10");
    connect_output(10, "DP-1", NULL);
    CHECK(surfaces == 0);
    connect_output(11, "DP-10", NULL);
    CHECK(surfaces == 1);
}

static void longer_name(void) {
    launch("DP-1");
    connect_output(10, "DP-10", NULL);
    connect_output(11, "eDP-1", NULL);
    CHECK(surfaces == 0);
    connect_output(12, "DP-1", NULL);
    CHECK(surfaces == 1);
}

static void same_descriptions(void) {
    launch("DP-2");
    handle_global(&state, NULL, 10, "wl_output", 4);
    handle_global(&state, NULL, 11, "wl_output", 4);
    announce(10, "DP-1", "Dell U2724D");
    CHECK(surfaces == 0);
    announce(11, "DP-2", "Dell U2724D");
    CHECK(surfaces == 1);
    CHECK(wl_list_length(&state.outputs) == 1 && find_output(11));
}

static void description_selector(void) {
    launch("Dell U2724D");
    connect_output(10, "DP-1", "Dell U2724D");
    connect_output(11, "DP-2", "Dell U2724D");
    CHECK(surfaces == 0);
}

static void missing_name(void) {
    launch("DP-1");
    connect_output(10, NULL, "DP-1");
    connect_output(11, "", NULL);
    CHECK(surfaces == 0);
}

static void old_output_version(void) {
    launch("DP-1");
    handle_global(&state, NULL, 10, "wl_output", 3);
    CHECK(binds == 0);
}

static void repeated_done(void) {
    launch("DP-1");
    connect_output(10, "DP-1", "Dell U2724D");
    output_scale(find_output(10), NULL, 2);
    announce(10, NULL, NULL);
    announce(10, NULL, "Dell U2724D 2");
    CHECK(binds == 1 && surfaces == 1 && find_output(10));
}

static void replug(void) {
    launch("DP-1");
    connect_output(10, "DP-1", NULL);
    handle_global_remove(&state, NULL, 10);
    connect_output(11, "DP-1", NULL);
    CHECK(binds == 1 && surfaces == 1);
}

static void replug_after_close(void) {
    launch("DP-1");
    connect_output(10, "DP-1", NULL);
    layer_surface_closed(find_output(10), NULL);
    connect_output(11, "DP-1", NULL);
    CHECK(binds == 1 && surfaces == 1);
}

// Without --qsw-exact, both builds must keep the upstream behavior
static void launch_stock(char *selector) {
    char *argv[] = {"gslapper", selector, "/video.mp4", NULL};
    parse(3, argv);
}

static void stock_matching(void) {
    launch_stock("eDP-1");
    connect_output(10, "eDP-1", NULL);
    CHECK(surfaces == 1);
    connect_output(11, "DP-1", NULL);
    CHECK(surfaces == 2);
    handle_global_remove(&state, NULL, 11);
    CHECK(!find_output(11));
    connect_output(12, "DP-1", NULL);
    CHECK(surfaces == 3);
}

static void stock_frame(void) {
    launch_stock("DP-1");
    connect_output(10, "DP-1", NULL);
    using_waylandsink = true;
    struct display_output *output = find_output(10);
    output->redraw_needed = true;
    int before = requests;
    frame_handle_done(output, NULL, 0);
    CHECK(requests == before + 1 && output->frame_callback);
}

static void write_file(const char *path, const char *text) {
    FILE *file = fopen(path, "w");
    CHECK(file && fputs(text, file) >= 0 && fclose(file) == 0);
}

static bool file_equals(const char *path, const char *text) {
    char content[4096];
    FILE *file = fopen(path, "r");
    CHECK(file);
    size_t length = fread(content, 1, sizeof(content) - 1, file);
    fclose(file);
    content[length] = '\0';
    return strcmp(content, text) == 0;
}

// test.sh runs every case in an empty directory with HOME set to it
static void write_watch_lists(void) {
    CHECK(mkdir(".config", 0700) == 0 && mkdir(".config/mpvpaper", 0700) == 0);
    write_file(".config/mpvpaper/pauselist", "pause-app\n");
    write_file(".config/mpvpaper/stoplist", "stop-app\n");
}

static void stock_watch_lists(void) {
    write_watch_lists();
    launch_stock("DP-1");
    set_watch_lists();
    CHECK(halt_info.pauselist && strcmp(halt_info.pauselist[0], "pause-app") == 0);
    CHECK(halt_info.stoplist && strcmp(halt_info.stoplist[0], "stop-app") == 0);
}

static void watch_lists(void) {
    write_watch_lists();
    launch("DP-1");
    set_watch_lists();
    CHECK(!halt_info.pauselist && !halt_info.stoplist);
}

// Leaves through exit_slapper(), as every fatal path in main() does
static void exit_child(void) {
    fflush(NULL);
    pid_t child = fork();
    CHECK(child >= 0);
    if (child == 0)
        exit_slapper(EXIT_FAILURE);
    int status;
    CHECK(waitpid(child, &status, 0) == child && WIFEXITED(status) && WEXITSTATUS(status) == EXIT_FAILURE);
}

static void stock_save_state(void) {
    char *argv[] = {"gslapper", "--state-file", "state", "DP-1", "/video.mp4", NULL};
    write_file("state", "keep");
    parse(5, argv);
    connect_output(10, "DP-1", NULL);
    exit_child();
    CHECK(!file_equals("state", "keep"));
}

static void keeps_saved_state(void) {
    char *argv[] = {"gslapper-qsw", "--qsw-exact", "--state-file", "state", "DP-1", "/video.mp4", NULL};
    write_file("state", "keep");
    parse(6, argv);
    // The connector is missing first, then connected
    exit_child();
    CHECK(file_equals("state", "keep"));
    connect_output(10, "DP-1", NULL);
    exit_child();
    CHECK(file_equals("state", "keep"));
}

static void check_listing(int argc, char **argv) {
    parse(argc, argv);
    CHECK(freopen("listing", "w", stdout));
    connect_output(10, "eDP-1", NULL);
    connect_output(11, "DP-1", NULL);
    fflush(stdout);

    char content[4096];
    FILE *file = fopen("listing", "r");
    CHECK(file);
    content[fread(content, 1, sizeof(content) - 1, file)] = '\0';
    fclose(file);
    CHECK(strstr(content, "Output: eDP-1 ") && strstr(content, "Output: DP-1 "));
    CHECK(surfaces == 0);
}

static void stock_list_outputs(void) {
    check_listing(2, (char *[]){"gslapper", "-d", NULL});
}

static void list_outputs_before_exact(void) {
    check_listing(5, (char *[]){"gslapper-qsw", "-d", "--qsw-exact", "DP-1", "/video.mp4", NULL});
}

static void list_outputs_after_exact(void) {
    check_listing(5, (char *[]){"gslapper-qsw", "--qsw-exact", "--help-output", "DP-1", "/video.mp4", NULL});
}

#ifndef QSW_STOCK
// Events already queued when the output goes away still reach these handlers before main() exits
static void check_no_work(struct display_output *output) {
    int before = requests;
    layer_surface_configure(output, NULL, 1, 1920, 1080);
    CHECK(requests == before && !output->egl_window && output->width == 0);
    output->redraw_needed = true;
    frame_handle_done(output, NULL, 0);
    CHECK(requests == before && !output->frame_callback);
}

static void no_work_after_removal(void) {
    launch("DP-1");
    connect_output(10, "DP-1", NULL);
    using_waylandsink = true;
    struct display_output *output = find_output(10);
    output->redraw_needed = true;
    int before = requests;
    frame_handle_done(output, NULL, 0);
    CHECK(requests == before + 1 && output->frame_callback); // Frames work until the output is lost
    handle_global_remove(&state, NULL, 10);
    check_no_work(output);
}

static void no_work_after_close(void) {
    launch("DP-1");
    connect_output(10, "DP-1", NULL);
    using_waylandsink = true;
    struct display_output *output = find_output(10);
    layer_surface_closed(output, NULL);
    check_no_work(output);
}

static int loss_status(void) {
    fflush(NULL);
    pid_t child = fork();
    CHECK(child >= 0);
    if (child == 0) {
        process_qsw_output_loss(&state);
        _exit(42); // Still running
    }
    int status;
    CHECK(waitpid(child, &status, 0) == child && WIFEXITED(status));
    return WEXITSTATUS(status);
}

static void exit_on_removal(void) {
    launch("DP-1");
    handle_global(&state, NULL, 9, "wl_output", 4);
    connect_output(10, "DP-1", NULL);
    handle_global_remove(&state, NULL, 9);
    handle_global_remove(&state, NULL, 99);
    CHECK(loss_status() == 42);
    handle_global_remove(&state, NULL, 10);
    CHECK(loss_status() == EXIT_FAILURE);
}

static void exit_on_close(void) {
    launch("DP-1");
    connect_output(10, "DP-1", NULL);
    CHECK(loss_status() == 42);
    layer_surface_closed(find_output(10), NULL);
    CHECK(loss_status() == EXIT_FAILURE);
    // Removal normally follows closure in the same batch of events
    handle_global_remove(&state, NULL, 10);
    CHECK(loss_status() == EXIT_FAILURE);
}
#endif

static const struct {
    const char *name;
    void (*run)(void);
} cases[] = {
    {"overlap", overlap},
    {"longer-selector", longer_selector},
    {"longer-name", longer_name},
    {"same-descriptions", same_descriptions},
    {"description-selector", description_selector},
    {"missing-name", missing_name},
    {"old-output-version", old_output_version},
    {"repeated-done", repeated_done},
    {"replug", replug},
    {"replug-after-close", replug_after_close},
    {"stock-matching", stock_matching},
    {"stock-frame", stock_frame},
    {"stock-watch-lists", stock_watch_lists},
    {"stock-save-state", stock_save_state},
    {"stock-list-outputs", stock_list_outputs},
    {"watch-lists", watch_lists},
    {"keeps-saved-state", keeps_saved_state},
    {"list-outputs-before-exact", list_outputs_before_exact},
    {"list-outputs-after-exact", list_outputs_after_exact},
#ifndef QSW_STOCK
    {"no-work-after-removal", no_work_after_removal},
    {"no-work-after-close", no_work_after_close},
    {"exit-on-removal", exit_on_removal},
    {"exit-on-close", exit_on_close},
#endif
};

int main(int argc, char **argv) {
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        if (argc == 1) {
            puts(cases[i].name);
        } else if (strcmp(argv[1], cases[i].name) == 0) {
            cases[i].run();
            return EXIT_SUCCESS;
        }
    }
    return argc == 1 ? EXIT_SUCCESS : 2;
}
