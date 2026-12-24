import SwiftUI

struct Dashboard: View {
    @ObservedObject var store: Store
    @State private var expanded = Set<String>()
    let height: CGFloat
    var dismiss: () -> Void = {}

    func day(_ stamp: String?) -> String {
        guard let stamp, stamp.count >= 10 else { return "unbekannt" }
        return stamp.prefix(10).split(separator: "-").reversed().joined(separator: ".")
    }

    func amounts(_ values: [Money]) -> some View {
        VStack(alignment: .trailing, spacing: 1) {
            if values.isEmpty { Text("–").foregroundStyle(.secondary) }
            ForEach(values.indices, id: \.self) { i in
                Text(values[i].text).foregroundStyle(values[i].value < 0 ? Color.red : Color.primary)
            }
        }.monospacedDigit().fixedSize()
    }

    func pill(_ count: Int) -> some View {
        Text("\(count)").font(.caption.bold()).foregroundStyle(.white)
            .padding(.horizontal, 6).padding(.vertical, 2).background(Color.blue, in: Capsule())
            .accessibilityLabel("\(count) ungelesen")
    }

    func account(_ a: Account) -> some View {
        let open = store.unreadOnly || expanded.contains(a.key)
        return VStack(spacing: 5) {
            Button {
                guard !store.unreadOnly, a.unread > 0 else { return }
                if open { expanded.remove(a.key) } else { expanded.insert(a.key) }
            } label: {
                HStack {
                    if a.unread > 0 && !store.unreadOnly {
                        Image(systemName: open ? "chevron.down" : "chevron.right").font(.caption)
                    }
                    VStack(alignment: .leading) {
                        Text(a.name).lineLimit(1)
                        Text("Stand " + day(a.updated)).font(.caption).foregroundStyle(.secondary)
                    }
                    if a.unread > 0 { pill(a.unread) }
                    Spacer()
                    amounts(a.balances)
                }.contentShape(Rectangle())
            }.help(a.name + " · Stand " + day(a.updated))
            if open && a.unread > 0 {
                LazyVStack(spacing: 5) {
                ForEach(a.preview.indices, id: \.self) { i in
                    let row = a.preview[i]
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(row.name.isEmpty ? "Buchung" : row.name).lineLimit(1).help(row.name)
                            Text(day(row.booking_date) + (row.booked ? "" : " · Vorgemerkt")).foregroundStyle(.secondary)
                        }
                        Spacer()
                        amounts([Money(amount: row.amount, currency: row.currency)])
                        Button { store.refresh(mark: [row.key]) } label: {
                            Image(systemName: "checkmark.circle").font(.title3).foregroundStyle(Color.accentColor)
                        }.help("Als gelesen markieren").accessibilityLabel("Als gelesen markieren").disabled(store.busy)
                    }.font(.caption).padding(7).background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 7))
                }
                }
            }
        }.padding(.leading, 17).padding(.vertical, 3)
    }

    func section(_ title: String, _ profile: Profile) -> some View {
        let accounts = profile.accounts.filter { $0.section == title }
        let count = accounts.reduce(0) { $0 + $1.unread }
        let key = store.foldKey(profile.name, title)
        let open = store.unreadOnly || store.folds[key] == true
        return VStack(spacing: 6) {
            let heading = HStack {
                    if !store.unreadOnly {
                        Image(systemName: open ? "chevron.down" : "chevron.right").font(.caption.bold())
                            .frame(width: 10).foregroundStyle(.secondary)
                    }
                    Text(title).lineLimit(1).help(title)
                    if count > 0 { pill(count) }
                    Spacer()
                    amounts(accounts.totals)
                }.fontWeight(.semibold).contentShape(Rectangle())
            if store.unreadOnly { heading } else {
                Button { store.folds[key] = !open } label: { heading }
                    .accessibilityValue(open ? "Ausgeklappt" : "Eingeklappt")
            }
            if open {
                ForEach(accounts.filter { !store.unreadOnly || $0.unread > 0 }, id: \.key) { account($0) }
            }
        }.padding(.horizontal, 12).padding(.vertical, 9)
        .background(.background.opacity(0.65), in: RoundedRectangle(cornerRadius: 10))
    }

    @ViewBuilder func content(_ profile: Profile) -> some View {
        if store.profiles.count > 1 {
            Picker("Profil", selection: $store.selected) {
                ForEach(store.profiles.indices, id: \.self) { i in
                    let p = store.profiles[i]
                    Text(p.name + (p.count > 0 ? "  (\(p.count))" : "")).tag(i)
                }
            }.pickerStyle(.segmented).labelsHidden().disabled(store.busy)
        }
        HStack {
            VStack(alignment: .leading, spacing: 3) {
                Text("Gesamt").font(.caption).foregroundStyle(.secondary)
                amounts(profile.accounts.totals).font(.title2.bold())
            }
            Spacer()
            if profile.count == 0 && !store.unreadOnly {
                Label("Alles gelesen", systemImage: "envelope.open").foregroundStyle(.secondary)
            } else {
            Button { store.unreadOnly.toggle() } label: {
                Label(store.unreadOnly ? "Alle Konten" : "\(profile.count) ungelesen",
                      systemImage: store.unreadOnly ? "list.bullet" : "envelope.fill")
                    .font(.callout.weight(.medium)).padding(.horizontal, 10).padding(.vertical, 6)
                    .foregroundStyle(Color.accentColor).background(Color.accentColor.opacity(0.12), in: Capsule())
            }
            }
        }.padding(.horizontal, 4)
        let rows = VStack(spacing: 5) {
                if profile.accounts.isEmpty { Text("Keine Konten").padding() }
                else if store.unreadOnly && profile.count == 0 { Text("Alles gelesen").padding() }
                ForEach(profile.sections, id: \.self) { name in
                    if !store.unreadOnly || profile.accounts.contains(where: { $0.section == name && $0.unread > 0 }) {
                        section(name, profile)
                    }
                }
            }.frame(maxWidth: .infinity)
        let visibleCount = profile.accounts.reduce(0) { count, account in
            let shown = store.unreadOnly || (expanded.contains(account.key)
                && store.folds[store.foldKey(profile.name, account.section)] == true)
            return count + (shown ? account.unread : 0)
        }
        ViewThatFits(in: .vertical) {
            if visibleCount <= 8 { rows.fixedSize(horizontal: false, vertical: true) }
            ScrollView { rows }.scrollIndicatorsFlash(onAppear: true)
        }.id("\(store.selected)-\(store.unreadOnly)")
    }

    var body: some View {
        VStack(spacing: 11) {
            HStack {
                Label("Bank Sinatra", systemImage: "building.columns.fill").font(.headline)
                Spacer()
                if store.busy { ProgressView().controlSize(.small) }
                Button { store.refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .help("Übersicht aktualisieren").accessibilityLabel("Übersicht aktualisieren").disabled(store.busy)
                Button { if let url = store.base { NSWorkspace.shared.open(url) } } label: {
                    Image(systemName: "arrow.up.right.square")
                }.help("Im Browser öffnen").accessibilityLabel("Im Browser öffnen")
            }.padding(.horizontal, 4)
            if !store.notice.isEmpty { Text(store.notice).foregroundStyle(.orange) }
            if !store.error.isEmpty {
                Image(systemName: "exclamationmark.triangle").padding(.top, 16).font(.largeTitle).foregroundStyle(.orange)
                Text(store.error).font(.headline)
                if let retry = store.retry { Text("Nächster Versuch um \(retry, style: .time)") }
                Button("Erneut versuchen") { store.refresh() }.buttonStyle(.borderedProminent).disabled(store.busy)
            } else if store.profiles.indices.contains(store.selected) {
                content(store.profiles[store.selected])
            } else { Text("Übersicht wird geladen …").padding() }
            Divider()
            HStack {
                if let checked = store.checked { Text("Geprüft \(checked, style: .time)") }
                Spacer()
                if let next = store.next { Text("Nächster Abruf \(next, style: .time)") }
            }.font(.caption).foregroundStyle(.secondary).padding(.horizontal, 4)
        }.onExitCommand { dismiss() }.buttonStyle(.plain).padding(14).frame(width: 390).frame(maxHeight: height)
    }
}

@main @MainActor final class Menu: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    static func main() {
        let delegate = Menu()
        _ = NSApplication.shared
        NSApp.delegate = delegate
        withExtendedLifetime(delegate) { NSApp.run() }
    }

    let store = Store()
    let panel = NSPopover()
    var item: NSStatusItem!
    var monitor: Any?

    func applicationDidFinishLaunching(_ notification: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        guard let button = item.button else { return }
        button.image = NSImage(systemSymbolName: "building.columns.fill", accessibilityDescription: "Bank Sinatra")
        button.imagePosition = .imageLeft
        button.target = self
        button.action = #selector(toggle)
        button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        panel.behavior = .applicationDefined
        panel.animates = false
        panel.delegate = self
        store.badge = { [weak button, weak self] text in
            button?.title = text.isEmpty ? "" : " " + text
            guard let store = self?.store else { return }
            button?.toolTip = store.error.isEmpty ? "Geprüft " + (store.checked?.formatted(date: .omitted, time: .shortened) ?? "–") : store.error
        }
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(refresh),
            name: NSWorkspace.didWakeNotification, object: nil)
        refresh()
    }

    @objc func refresh() { store.refresh() }
    @objc func openSite() { if let url = store.base { NSWorkspace.shared.open(url) } }
    @objc func quit() { NSApp.terminate(nil) }

    @objc func toggle() {
        guard let button = item.button else { return }
        let right = NSApp.currentEvent?.type == .rightMouseUp || NSApp.currentEvent?.modifierFlags.contains(.control) == true
        if panel.isShown { panel.close(); if !right { return } }
        if right {
            let menu = NSMenu()
            for (name, action) in [("Aktualisieren", #selector(refresh)), ("Im Browser öffnen", #selector(openSite)),
                                   ("Bank Sinatra beenden", #selector(quit))] {
                menu.addItem(withTitle: name, action: action, keyEquivalent: "").target = self
            }
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: button.bounds.height), in: button)
            return
        }
        if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
        store.visible = true
        store.refresh()
        let height = min(560, (button.window?.screen?.visibleFrame.height ?? 700) - 48)
        let host = NSHostingController(rootView: Dashboard(store: store, height: height, dismiss: { [weak self] in self?.panel.close() }))
        host.sizingOptions = [.preferredContentSize, .intrinsicContentSize]
        panel.contentViewController = host
        NSApp.activate()
        panel.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        panel.contentViewController?.view.window?.makeKey()
        monitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]) {
            [weak self] _ in self?.closeOutside()
        }
    }

    // A status click can deactivate the app before the button sends mouse-up.
    private func closeOutside() {
        if let button = item.button, let window = button.window,
           window.convertToScreen(button.convert(button.bounds, to: nil)).contains(NSEvent.mouseLocation) { return }
        panel.close()
    }

    func applicationDidResignActive(_ notification: Notification) { closeOutside() }

    func popoverDidClose(_ notification: Notification) {
        guard !panel.isShown else { return }
        if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
        store.visible = false
        store.profiles = []
        store.unreadOnly = false
        store.notice = ""
        panel.contentViewController = nil
    }
}
