# SPDX-License-Identifier: GPL-3.0-only
"""The window: Releases, Preview and Imported."""
import subprocess
import sys
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import APP_ID, APP_NAME, REPO_URL, gdkkey, paths  # noqa: E402
from .jobs import Job, last_error  # noqa: E402

BOL_URL = "https://github.com/Wyze3306/BedrockOnLinux"
BASE_URL = "https://github.com/MCMrARM/mc-w10-version-launcher"
TABS = (("release", "Releases", "starred-symbolic"),
        ("preview", "Preview", "applications-science-symbolic"),
        ("imported", "Imported", "folder-download-symbolic"))


def dispatch(function, *args):
    def run():
        function(*args)
        return GLib.SOURCE_REMOVE
    GLib.idle_add(run)


def human_size(size):
    return f"{size / 2**30:.1f} GiB" if size >= 2**30 \
        else f"{size / 2**20:.0f} MiB"


def item_key(item):
    return item.get("path") or f"{item['edition']}/{item['version']}"


def item_target(item):
    return [item["path"]] if item.get("path") \
        else [item["edition"], item["version"]]


class VersionRow(Gtk.ListBoxRow):
    """One version. Launch and Remove once it is here, Download before."""

    def __init__(self, window, item):
        super().__init__(activatable=False, selectable=False)
        self.window, self.item = window, item
        self.key = item_key(item)

        box = Gtk.Box(spacing=8, margin_top=10, margin_bottom=10,
                      margin_start=14, margin_end=14)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                       hexpand=True, valign=Gtk.Align.CENTER)
        heading = Gtk.Box(spacing=8)
        title = Gtk.Label(label=item["version"], xalign=0)
        title.add_css_class("heading")
        heading.append(title)
        badges = []
        if item["edition"] == "uwp":
            badges.append("UWP")
        if item["tab"] == "imported" and item["edition"] == "preview":
            badges.append("Preview")
        if self.key in window.new_keys:
            badges.append("New")
        for name in badges:
            badge = Gtk.Label(label=name)
            for css in ("caption", "accent"):
                badge.add_css_class(css)
            heading.append(badge)
        self.status = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        for css in ("caption", "dim-label"):
            self.status.add_css_class(css)
        self.bar = Gtk.ProgressBar(visible=False, margin_top=4)
        for child in (heading, self.status, self.bar):
            text.append(child)
        box.append(text)

        def button(label, css, handler):
            widget = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            if css:
                widget.add_css_class(css)
            widget.connect("clicked", lambda _b: handler(item))
            box.append(widget)
            return widget

        self.download = button("Download", None, window.download)
        self.cancel = button("Cancel", None, window.cancel_transfer)
        self.launch = button("Launch", "suggested-action", window.launch)
        self.remove = button("Remove", "destructive-action",
                             window.confirm_remove)
        self.set_child(box)
        self.refresh()

    def refresh(self):
        window, installed = self.window, self.item["installed"]
        transfer = window.transfers.get(self.key)
        playing = window.playing == self.key
        removing = self.key in window.removing
        self.download.set_visible(not installed and transfer is None)
        self.cancel.set_visible(transfer is not None)
        self.cancel.set_sensitive(not (transfer or {}).get("cancelling"))
        for widget in (self.launch, self.remove):
            widget.set_visible(installed and transfer is None)
        self.launch.set_sensitive(window.playing is None and not removing)
        self.remove.set_sensitive(not playing and not removing)
        if transfer is not None:
            text = transfer["text"]
        elif removing:
            text = "Removing…"
        elif playing:
            text = window.play_text
        elif installed:
            text = "  ·  ".join(filter(None, (
                "Installed", human_size(self.item.get("size") or 0),
                "assertions off" if self.item.get("assertions_off") else None,
                self.item.get("source"))))
        else:
            text = "Not installed"
        self.status.set_text(text)
        self.bar.set_visible(transfer is not None and transfer["active"])
        if transfer is not None and transfer["active"]:
            if transfer["fraction"] is None:
                self.bar.pulse()
            else:
                self.bar.set_fraction(transfer["fraction"])


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME,
                         default_width=780, default_height=640)
        self.settings = paths.load_settings()
        self.bol = paths.find_bol(self.settings)
        self.items, self.rows, self.new_keys = [], {}, set()
        self.signed_in = True
        self.transfers = {}     # key -> what its row shows; all queued ones
        self.queue = deque()    # keys waiting; BedrockOnLinux does one a time
        self.transfer_job = None
        self.removing = set()
        self.playing, self.play_text = None, ""
        self.checking = False
        self.build()
        self.connect("close-request", self.on_close)
        self.render()
        # What is cached shows at once, then the servers are asked.
        self.load(refresh=False, then=lambda: self.load(refresh=True))

    # ---------------------------------------------------------- the window

    def build(self):
        self.stack = Adw.ViewStack()
        self.lists, self.pages = {}, {}
        for tab, title, icon in TABS:
            rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                               valign=Gtk.Align.START)
            rows.add_css_class("boxed-list")
            rows.set_filter_func(self.row_visible)
            clamp = Adw.Clamp(child=rows, maximum_size=760, margin_top=12,
                              margin_bottom=18, margin_start=12,
                              margin_end=12)
            page = Gtk.Stack()
            page.add_named(Gtk.ScrolledWindow(child=clamp, vexpand=True),
                           "list")
            empty = Adw.StatusPage(icon_name=icon)
            page.add_named(empty, "empty")
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            if tab == "imported":
                bar = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER,
                              margin_top=12)
                for label, handler in (
                        ("Import file…", self.choose_file),
                        ("Import game folder…", self.choose_folder)):
                    button = Gtk.Button(label=label)
                    button.connect("clicked", handler)
                    bar.append(button)
                outer.append(bar)
                # An import has no version yet, so no row to report on.
                self.import_box = Gtk.Box(spacing=12, visible=False,
                                          margin_top=12, margin_start=26,
                                          margin_end=26)
                self.import_text = Gtk.Label(
                    xalign=0, ellipsize=Pango.EllipsizeMode.END,
                    hexpand=True)
                self.import_bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER,
                                                  hexpand=True)
                self.import_cancel = Gtk.Button(label="Cancel")
                self.import_cancel.connect(
                    "clicked", lambda _b: self.cancel_key("import"))
                for child in (self.import_text, self.import_bar,
                              self.import_cancel):
                    self.import_box.append(child)
                outer.append(self.import_box)
            outer.append(page)
            self.stack.add_titled_with_icon(outer, tab, title, icon)
            self.lists[tab], self.pages[tab] = rows, (page, empty)

        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(
            stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        self.refresh_button = Gtk.Button(icon_name="view-refresh-symbolic",
                                         tooltip_text="Check for new versions")
        self.refresh_button.connect("clicked",
                                    lambda _b: self.load(refresh=True))
        header.pack_start(self.refresh_button)
        menu, first, last = Gio.Menu(), Gio.Menu(), Gio.Menu()
        first.append("Installed versions only", "win.installed-only")
        first.append("Show old UWP releases", "win.show-uwp")
        middle = Gio.Menu()
        middle.append("Sign in to download…", "win.sign-in")
        middle.append("Add GDK test key…", "win.add-key")
        middle.append("Open BedrockOnLinux", "win.open-bol")
        middle.append("Locate BedrockOnLinux…", "win.locate-bol")
        last.append("Open data folder", "win.open-data")
        last.append("Open logs", "win.open-logs")
        last.append(f"About {APP_NAME}", "win.about")
        for section in (first, middle, last):
            menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic",
                                       menu_model=menu, primary=True,
                                       tooltip_text="Menu"))
        for name, handler in (
                ("sign-in", self.sign_in), ("open-bol", self.open_bol),
                ("add-key", lambda *_: self.bol and self.choose_key()),
                ("locate-bol", self.locate_bol),
                ("open-data", lambda *_: self.open_folder(paths.DATA)),
                ("open-logs", lambda *_: self.open_folder(paths.LOGS)),
                ("about", self.about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        for name in ("installed-only", "show-uwp"):
            action = Gio.SimpleAction.new_stateful(
                name, None,
                GLib.Variant.new_boolean(bool(self.settings.get(name))))
            action.connect("activate", self.toggle_setting)
            self.add_action(action)

        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", self.on_banner)
        self.toasts = Adw.ToastOverlay(child=self.stack)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        self.set_content(view)

    def toggle_setting(self, action, _parameter):
        value = not action.get_state().get_boolean()
        action.set_state(GLib.Variant.new_boolean(value))
        self.settings[action.get_name()] = value
        paths.save_settings(self.settings)
        self.apply_filters()

    def item_visible(self, item):
        if item["installed"] or item_key(item) in self.transfers:
            return True
        return not (self.settings.get("installed-only")
                    or (item["edition"] == "uwp"
                        and not self.settings.get("show-uwp")))

    def row_visible(self, row):
        return self.item_visible(row.item)

    def apply_filters(self):
        for tab, (page, empty) in self.pages.items():
            self.lists[tab].invalidate_filter()
            shown = any(self.item_visible(i) for i in self.items
                        if i["tab"] == tab)
            page.set_visible_child_name("list" if shown else "empty")
            if tab == "imported":
                empty.set_title("No imported versions")
                empty.set_description(
                    "Import an .msixvc, .appx or .zip file, or a folder with "
                    "an extracted game.")
            elif self.checking:
                empty.set_title("Checking for versions…")
                empty.set_description(None)
            else:
                empty.set_title("No versions to show")
                empty.set_description(
                    "Refresh to try again, or turn off “Installed versions "
                    "only” in the menu.")

    def render(self):
        """Rebuild every row from self.items."""
        self.rows = {}
        for rows in self.lists.values():
            rows.remove_all()
        for item in self.items:
            row = VersionRow(self, item)
            self.rows[row.key] = row
            self.lists[item["tab"]].append(row)
        self.apply_filters()
        self.update_banner()

    def refresh_rows(self):
        for row in self.rows.values():
            row.refresh()
        state = self.transfers.get("import")
        self.import_box.set_visible(state is not None)
        if state:
            self.import_text.set_text(state["text"])
            self.import_cancel.set_sensitive(not state.get("cancelling"))
            if state["fraction"] is None:
                self.import_bar.pulse()
            else:
                self.import_bar.set_fraction(state["fraction"])

    def update_banner(self):
        if self.bol is None:
            self.banner.set_title("BedrockOnLinux was not found. It is needed "
                                  "to download and run Minecraft.")
            self.banner.set_button_label("Get it")
        elif not self.signed_in:
            self.banner.set_title("Sign in with the Microsoft account that "
                                  "owns Minecraft to download versions.")
            self.banner.set_button_label("Sign in")
        self.banner.set_revealed(self.bol is None or not self.signed_in)

    def on_banner(self, _banner):
        if self.bol is None:
            Gtk.UriLauncher(uri=BOL_URL + "/releases/latest").launch(self)
        else:
            self.sign_in()

    # ------------------------------------------------------------ messages

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text)))

    def failed(self, heading, text):
        dialog = Adw.AlertDialog(heading=heading, body=text)
        dialog.add_response("logs", "Open logs")
        dialog.add_response("close", "Close")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.connect("response", lambda _d, answer: answer == "logs"
                       and self.open_folder(paths.LOGS))
        dialog.present(self)

    def job(self, kind, args, on_event, on_exit):
        return Job.bridge(kind, self.bol, args, on_event, on_exit, dispatch)

    # -------------------------------------------------------- version lists

    def load(self, refresh, then=None):
        if self.bol is None or self.checking:
            return
        self.checking = True
        self.refresh_button.set_sensitive(False)
        self.apply_filters()
        result = {}

        def on_event(event):
            if event["event"] in ("list", "error"):
                result.update(event)

        def on_exit(_code):
            self.checking = False
            self.refresh_button.set_sensitive(True)
            if result.get("event") == "list":
                self.items = result["items"]
                self.signed_in = result["signed_in"]
                self.mark_new(refresh and not result["errors"])
                for error in result["errors"]:
                    self.toast(f"Could not check {error}")
            else:
                self.toast(result.get("message")
                           or "The versions could not be listed")
            self.render()
            if then:
                then()

        self.job("list", ["--refresh"] if refresh else [], on_event, on_exit)

    def mark_new(self, remember):
        """Badge what was not listed the last time the servers were asked."""
        listed = {item_key(i) for i in self.items if not i.get("path")}
        known = self.settings.get("known")
        if known is not None:
            fresh = listed - set(known)
            self.new_keys |= fresh
            if fresh and remember:
                self.toast(f"{len(fresh)} new version"
                           f"{'s' if len(fresh) != 1 else ''} available")
        if remember:
            self.settings["known"] = sorted(listed)
            paths.save_settings(self.settings)

    # ------------------------------------------------- downloads and imports

    def download(self, item):
        self.enqueue(item_key(item), "install",
                     [item["edition"], item["version"]], item["version"])

    def start_import(self, path, *options):
        if self.bol is None:
            self.toast("BedrockOnLinux is needed to import a version")
        elif "import" in self.transfers:
            self.toast("Another import is still running")
        else:
            self.enqueue("import", "import", [path, *options],
                         Path(path).name)

    def enqueue(self, key, kind, args, name):
        self.transfers[key] = {"kind": kind, "args": args, "name": name,
                               "text": "Waiting…", "fraction": 0.0,
                               "active": False}
        self.queue.append(key)
        self.next_transfer()
        self.refresh_rows()

    def next_transfer(self):
        if self.transfer_job is not None or not self.queue:
            return
        key = self.queue.popleft()
        state = self.transfers[key]
        state.update(active=True, fraction=None, text="Preparing…")
        result = {}

        def on_event(event):
            kind = event["event"]
            if kind == "progress" and not state.get("cancelling"):
                done, total = event["done"], event["total"]
                state["fraction"] = min(done / total, 1) if total else None
                verb = event.get("label") or (
                    "Importing" if state["kind"] == "import"
                    else "Downloading and installing")
                state["text"] = f"{verb}…" if not total else (
                    f"{verb}…  {human_size(done)} of {human_size(total)}")
            elif kind == "message" and not state.get("cancelling") \
                    and event["level"] in ("::", "!!"):
                state["text"] = event["text"]
            elif kind in ("error", "cancelled", "done"):
                result.update(event)
            self.refresh_rows()

        def on_exit(_code):
            self.transfer_job = None
            del self.transfers[key]
            outcome = result.get("event")
            if outcome == "done":
                self.toast(f"{state['name']} is ready")
            elif outcome == "cancelled":
                self.toast(f"{state['name']} was cancelled")
            elif result.get("code") == "signin":
                self.signed_in = False
                self.ask_sign_in(result["message"])
            elif result.get("code") == "key":
                self.ask_key(result["message"], state["args"][0])
            else:
                self.failed(f"{state['name']} could not be installed",
                            result.get("message")
                            or "The operation stopped unexpectedly.")
            self.refresh_rows()
            self.update_banner()
            self.next_transfer()
            self.reload_after_change()

        self.transfer_job = (key, self.job(state["kind"], state["args"],
                                           on_event, on_exit))

    def reload_after_change(self):
        """List again, or once the check in progress is over."""
        if not self.checking:
            self.load(refresh=False)
            return

        def retry():
            if self.checking:
                return GLib.SOURCE_CONTINUE
            self.load(refresh=False)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(300, retry)

    def cancel_transfer(self, item):
        self.cancel_key(item_key(item))

    def cancel_key(self, key):
        if key in self.queue:
            self.queue.remove(key)
            del self.transfers[key]
        elif self.transfer_job and self.transfer_job[0] == key:
            self.transfers[key].update(cancelling=True, fraction=None,
                                       text="Cancelling…")
            self.transfer_job[1].cancel()
        self.refresh_rows()

    def choose_file(self, _button):
        dialog = Gtk.FileDialog(title="Import a Minecraft version")
        packages = Gtk.FileFilter(name="Minecraft packages")
        for suffix in ("msixvc", "appx", "msix", "appxbundle", "msixbundle",
                       "zip"):
            packages.add_suffix(suffix)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(packages)
        dialog.set_filters(filters)
        dialog.open(self, None, self.on_chosen, "open_finish")

    def ask_key(self, text, package):
        # Downloading the GDK already means agreeing to its licence, so this
        # has to be said before, not after.
        dialog = Adw.AlertDialog(heading="Test key needed", body=(
            f"{text}\n\nChoose a .cik file, or let the launcher find the key in "
            "Microsoft's GDK. That downloads about 200 MB from Microsoft. By "
            "downloading you agree to the Microsoft GDK License."))
        dialog.set_extra_child(Gtk.LinkButton(
            uri=gdkkey.LICENSE_URL, label="Microsoft GDK License"))
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("choose", "Choose key file…")
        dialog.add_response("find", "Agree and download")

        def on_response(_dialog, answer):
            if answer == "choose":
                self.choose_key(package)
            elif answer == "find":
                self.start_import(package, "--find-key")
        dialog.connect("response", on_response)
        dialog.present(self)

    def choose_key(self, package=None):
        """Add the key, then carry on with the import that asked for it."""
        def on_chosen(dialog, result):
            try:
                path = dialog.open_finish(result).get_path()
            except GLib.Error:
                return
            if path:
                self.add_key(path, package)
        Gtk.FileDialog(title="Choose the GDK test key (.cik)") \
            .open(self, None, on_chosen)

    def add_key(self, path, package=None):
        result = {}

        def on_event(event):
            if event["event"] == "error":
                result.update(event)

        def on_exit(code):
            if code != 0:
                self.failed("The key was not added", result.get("message")
                            or "Unknown error.")
                return
            self.toast("The test key was added")
            if package:
                self.start_import(package)
        self.job("add-key", [path], on_event, on_exit)

    def choose_folder(self, _button):
        dialog = Gtk.FileDialog(title="Choose the folder with "
                                      "Minecraft.Windows.exe")
        dialog.select_folder(self, None, self.on_chosen,
                             "select_folder_finish")

    def on_chosen(self, dialog, result, finish):
        try:
            chosen = getattr(dialog, finish)(result)
        except GLib.Error:
            return  # dismissed
        if chosen.get_path():
            self.start_import(chosen.get_path())
        else:
            self.toast("Choose a file on this computer")

    # ---------------------------------------------------- launch and remove

    def launch(self, item):
        if self.playing is not None:
            return
        self.playing, self.play_text = item_key(item), "Starting…"
        self.refresh_rows()
        result = {}

        def on_event(event):
            if event["event"] == "message" and event["level"] == "::":
                self.play_text = event["text"]
            elif event["event"] == "launching":
                self.play_text = "Running"
            elif event["event"] == "error":
                result.update(event)
            self.refresh_rows()

        def on_exit(code):
            self.playing = None
            self.refresh_rows()
            if result.get("code") == "signin":
                self.ask_sign_in(result["message"])
            elif code != 0:
                self.failed(f"Minecraft {item['version']} did not run",
                            result.get("message") or last_error(job.log)
                            or f"It stopped with exit code {code}.")

        job = self.job("launch", item_target(item), on_event, on_exit)

    def confirm_remove(self, item):
        dialog = Adw.AlertDialog(
            heading=f"Remove {item['version']}?",
            body="This deletes this version's game files. Your worlds and "
                 "settings are stored elsewhere and are kept.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance(
            "remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, answer: answer == "remove"
                       and self.remove_version(item))
        dialog.present(self)

    def remove_version(self, item):
        key = item_key(item)
        self.removing.add(key)
        self.refresh_rows()
        result = {}

        def on_event(event):
            if event["event"] == "error":
                result.update(event)

        def on_exit(code):
            self.removing.discard(key)
            self.refresh_rows()
            if code == 0:
                self.toast(f"{item['version']} was removed")
            else:
                self.failed(f"{item['version']} could not be removed",
                            result.get("message") or "Unknown error.")
            self.reload_after_change()

        self.job("remove", item_target(item), on_event, on_exit)

    # -------------------------------------------------------- BedrockOnLinux

    def ask_sign_in(self, text):
        dialog = Adw.AlertDialog(heading="Sign in needed", body=text)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("sign-in", "Sign in")
        dialog.set_response_appearance("sign-in",
                                       Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda _d, answer: answer == "sign-in"
                       and self.sign_in())
        dialog.present(self)

    def sign_in(self, *_):
        if self.bol is None:
            return
        self.toast("Opening Microsoft's sign-in window…")

        def on_exit(code):
            if code == 0:
                self.toast("You are signed in")
            else:
                self.failed("Sign-in did not finish", last_error(job.log)
                            or "Try again, or sign in from BedrockOnLinux.")
            self.reload_after_change()

        job = Job("sign-in", paths.bol_command(self.bol, "store-login"),
                  lambda _event: None, on_exit, dispatch)

    def open_bol(self, *_):
        if self.bol:
            subprocess.Popen(paths.bol_command(self.bol, "gui"),
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)

    def locate_bol(self, *_):
        def on_chosen(dialog, result):
            try:
                folder = dialog.select_folder_finish(result).get_path()
            except GLib.Error:
                return
            found = folder and paths.bol_root_in(folder)
            if not found:
                self.toast("BedrockOnLinux is not in that folder")
                return
            self.settings["bol_path"] = str(found)
            paths.save_settings(self.settings)
            self.bol = found
            self.update_banner()
            self.reload_after_change()
        Gtk.FileDialog(title="Choose the BedrockOnLinux folder") \
            .select_folder(self, None, on_chosen)

    # ---------------------------------------------------------------- other

    def open_folder(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        Gtk.FileLauncher(file=Gio.File.new_for_path(str(folder))).launch(self)

    def about(self, *_):
        dialog = Adw.AboutDialog(
            application_name=APP_NAME, application_icon=APP_ID,
            version=paths.version(), license_type=Gtk.License.GPL_3_0_ONLY,
            comments="Switch between Minecraft Bedrock versions on Linux.\n\n"
                     "Based on MCLauncher (mc-w10-version-launcher) by "
                     "MCMrARM and contributors. Vibe coded with Claude Code. "
                     "Not affiliated with Mojang or Microsoft.")
        dialog.add_link("Source code on GitHub", REPO_URL)
        dialog.add_link("mc-w10-version-launcher", BASE_URL)
        dialog.add_link("BedrockOnLinux", BOL_URL)
        dialog.present(self)

    def on_close(self, _window):
        if self.transfer_job is None:
            return False
        dialog = Adw.AlertDialog(
            heading="Stop and quit?",
            body="A version is still being downloaded or imported. Quitting "
                 "cancels it.")
        dialog.add_response("stay", "Keep open")
        dialog.add_response("quit", "Stop and quit")
        dialog.set_response_appearance("quit",
                                       Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("stay")

        def answered(_dialog, answer):
            if answer == "quit":
                if self.transfer_job:
                    self.transfer_job[1].cancel()
                self.destroy()
        dialog.connect("response", answered)
        dialog.present(self)
        return True


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_startup(self):
        Adw.Application.do_startup(self)
        icons = Path(__file__).resolve().parent.parent / "data" / "icons"
        Gtk.IconTheme.get_for_display(
            Gdk.Display.get_default()).add_search_path(str(icons))

    def do_activate(self):
        (self.get_active_window() or Window(self)).present()


def main():
    return App().run(sys.argv)
