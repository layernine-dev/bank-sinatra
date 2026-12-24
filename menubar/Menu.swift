import SwiftUI

// A small monochrome version of the web logo, with space below the hatband.
@MainActor private let logo = bankIcon(unread: false)
@MainActor private let highlightedLogo = bankIcon(unread: true)

private func bankIcon(unread: Bool) -> NSImage {
    let image = NSImage(size: NSSize(width: 20, height: 20), flipped: true) { _ in
        (unread ? NSColor.systemOrange : NSColor.black).setFill()
        let path = NSBezierPath()
        path.move(to: NSPoint(x: 4, y: 7))
        path.line(to: NSPoint(x: 5, y: 2))
        path.curve(to: NSPoint(x: 10, y: 2), controlPoint1: NSPoint(x: 5, y: 0), controlPoint2: NSPoint(x: 8, y: 2))
        path.curve(to: NSPoint(x: 15, y: 1), controlPoint1: NSPoint(x: 12, y: 2), controlPoint2: NSPoint(x: 14, y: -1))
        path.line(to: NSPoint(x: 16, y: 5))
        path.close()
        path.move(to: NSPoint(x: 0, y: 8))
        path.line(to: NSPoint(x: 20, y: 5.5))
        path.curve(to: NSPoint(x: 0, y: 8), controlPoint1: NSPoint(x: 18, y: 10), controlPoint2: NSPoint(x: 3, y: 11))
        path.fill()
        for x in [3, 7, 11, 15] { NSRect(x: x, y: 11, width: 2, height: 5).fill() }
        NSRect(x: 1, y: 17, width: 18, height: 2).fill()
        return true
    }
    image.isTemplate = !unread
    image.accessibilityDescription = unread ? "Bank Sinatra, ungelesene Buchungen" : "Bank Sinatra"
    return image
}

extension Store {
    func choices(_ profile: Profile) -> [(id: String, name: String, amounts: [Money])] {
        switch display {
        case "section":
            return profile.sections.map { section in
                (foldKey(profile.name, section), section, profile.accounts.filter { $0.section == section }.totals)
            }
        case "account":
            return profile.accounts.map { (foldKey(profile.name, $0.key), $0.name, $0.balances) }
        case "category":
            return (profile.monthly ?? []).map {
                (foldKey(profile.name, $0.path.joined(separator: "\u{0}")), $0.path.joined(separator: " › "), $0.balances)
            }
        default: return []
        }
    }

    var title: String {
        if !error.isEmpty { return "!" }
        if display == "none" { return "" }
        if display == "checked" { return checked?.formatted(date: .omitted, time: .shortened) ?? "–" }
        guard let profile else { return "–" }
        switch display {
        case "latest":
            let stamps = profile.accounts.compactMap(\.updated)
            let dates = stamps.compactMap { stamp in
                (try? Date(stamp, strategy: .iso8601)) ??
                    (try? Date(stamp, strategy: Date.ISO8601FormatStyle(includingFractionalSeconds: true)))
            }
            guard let latest = dates.max() else { return "–" }
            return latest.formatted(date: Calendar.current.isDateInToday(latest) ? .omitted : .numeric, time: .shortened)
        case "total": return profile.accounts.totals.map(\.text).joined(separator: " · ")
        default:
            guard let choice = choices(profile).first(where: { $0.id == source }) else { return "–" }
            if choice.amounts.isEmpty { return display == "category" ? 0.formatted() : "–" }
            return choice.amounts.map(\.text).joined(separator: " · ")
        }
    }
}

struct Preferences: View {
    @ObservedObject var store: Store

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Menüleiste").font(.headline)
            if !store.error.isEmpty {
                Text(store.error).foregroundStyle(.orange)
            } else if store.busy && store.profiles.isEmpty {
                Text("Profile werden geladen …").foregroundStyle(.secondary)
            }
            Form {
                Picker("Anzeige", selection: $store.display) {
                    Text("Kein Zusatz").tag("none")
                    Text("Gesamtsumme").tag("total")
                    Text("Summe einer Sektion").tag("section")
                    Text("Kontostand").tag("account")
                    Text("Kategorie · laufender Monat").tag("category")
                    Text("Neuester Kontostand · Zeit").tag("latest")
                    Text("Letzte Prüfung · Zeit").tag("checked")
                }
                if !store.profiles.isEmpty && !["none", "checked"].contains(store.display) {
                    Picker("Festes Profil", selection: $store.pinned) {
                        if store.profile == nil { Text("Bitte auswählen").tag(store.pinned) }
                        ForEach(store.profiles, id: \.name) { profile in
                            Text(profile.name).tag(store.foldKey(profile.name, ""))
                        }
                    }
                }
                if let profile = store.profile, ["section", "account", "category"].contains(store.display) {
                    let options = store.choices(profile)
                    Picker("Quelle", selection: $store.source) {
                        if !options.contains(where: { $0.id == store.source }) {
                            Text("Bitte auswählen").tag(store.source)
                        }
                        ForEach(options, id: \.id) { option in Text(option.name).tag(option.id) }
                    }
                }
                Picker("Ungelesen", selection: $store.indicator) {
                    Text("Aus").tag("off")
                    Text("Zahl").tag("number")
                    Text("Badge mit Zahl").tag("badge")
                    Text("Symbol einfärben").tag("color")
                }
            }.formStyle(.columns)
            Text("Das Profil der Menüleiste bleibt beim Blättern fest. Ungelesene Buchungen zählen für alle Profile mit aktiviertem Badge.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Text("Beträge in der Menüleiste sind auch bei Bildschirmfreigaben sichtbar.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }.buttonStyle(.automatic).padding(6)
    }
}


struct Dashboard: View {
    @ObservedObject var store: Store
    @State private var expanded = Set<String>()
    let height: CGFloat
    var dismiss: () -> Void = {}

    func day(_ stamp: String?) -> String {
        guard let stamp, let date = try? Date.ISO8601FormatStyle(timeZone: .gmt)
            .year().month().day().parse(String(stamp.prefix(10))) else { return "unbekannt" }
        var style = Date.FormatStyle(date: .numeric, time: .omitted)
        style.timeZone = .gmt
        return date.formatted(style)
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
                HStack(spacing: 8) {
                    Image(systemName: open ? "chevron.down" : "chevron.right").font(.caption)
                        .frame(width: 10).opacity(a.unread > 0 && !store.unreadOnly ? 1 : 0)
                    VStack(alignment: .leading) {
                        HStack(spacing: 5) {
                            Text(a.name).lineLimit(1)
                            if a.unread > 0 { pill(a.unread).fixedSize() }
                        }
                        Text("Stand " + day(a.updated)).font(.caption).foregroundStyle(.secondary)
                    }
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
        }.padding(.leading, 18).padding(.vertical, 3)
    }

    func section(_ title: String, _ profile: Profile) -> some View {
        let accounts = profile.accounts.filter { $0.section == title }
        let count = accounts.reduce(0) { $0 + $1.unread }
        let key = store.foldKey(profile.name, title)
        let open = store.unreadOnly || store.folds[key] == true
        return VStack(spacing: 6) {
            let heading = HStack(spacing: 8) {
                    Image(systemName: open ? "chevron.down" : "chevron.right").font(.caption.bold())
                        .frame(width: 10).foregroundStyle(.secondary).opacity(store.unreadOnly ? 0 : 1)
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
                Image(nsImage: logo)
                Text("Bank Sinatra").font(.headline)
                Spacer()
                if store.busy { ProgressView().controlSize(.small) }
                Button { store.settings.toggle() } label: {
                    Image(systemName: store.settings ? "checkmark" : "gearshape")
                }.help(store.settings ? "Fertig" : "Einstellungen").accessibilityLabel(store.settings ? "Fertig" : "Einstellungen")
                Button { store.refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .help("Übersicht aktualisieren").accessibilityLabel("Übersicht aktualisieren").disabled(store.busy)
                Button { if let url = store.base { NSWorkspace.shared.open(url) } } label: {
                    Image(systemName: "arrow.up.right.square")
                }.help("Im Browser öffnen").accessibilityLabel("Im Browser öffnen")
            }.padding(.horizontal, 4)
            if !store.notice.isEmpty { Text(store.notice).foregroundStyle(.orange) }
            if store.settings { Preferences(store: store) }
            else if !store.error.isEmpty {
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
        button.image = logo
        button.imagePosition = .imageLeft
        button.target = self
        button.action = #selector(toggle)
        button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        panel.behavior = .applicationDefined
        panel.animates = false
        panel.delegate = self
        store.updateTitle = { [weak self] in self?.updateTitle() }
        preparePanel()
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(refresh),
            name: NSWorkspace.didWakeNotification, object: nil)
        refresh()
    }

    private func preparePanel() {
        guard let button = item.button else { return }
        let height = min(560, (button.window?.screen?.visibleFrame.height ?? 700) - 48)
        let host = NSHostingController(rootView: Dashboard(store: store, height: height, dismiss: { [weak self] in self?.panel.close() }))
        host.sizingOptions = [.preferredContentSize, .intrinsicContentSize]
        panel.contentViewController = host
        host.loadViewIfNeeded()
    }

    private func updateTitle() {
        guard let button = item.button else { return }
        let count = store.error.isEmpty ? store.unread : ""
        var text = store.title
        if store.indicator == "number" && !count.isEmpty { text += (text.isEmpty ? "" : "  ") + count }
        let title = NSMutableAttributedString(string: text.isEmpty ? "" : " " + text)
        button.image = !count.isEmpty && store.indicator == "color" ? highlightedLogo : logo
        if !count.isEmpty && store.indicator == "badge" {
            let number = count
            let attrs: [NSAttributedString.Key: Any] = [.font: NSFont.boldSystemFont(ofSize: 10), .foregroundColor: NSColor.white]
            let size = (number as NSString).size(withAttributes: attrs)
            let h: CGFloat = 16
            let w = max(h, ceil(size.width) + 8)
            let attachment = NSTextAttachment()
            attachment.image = NSImage(size: NSSize(width: w, height: h), flipped: false) { rect in
                NSColor.systemRed.setFill()
                NSBezierPath(roundedRect: rect, xRadius: h / 2, yRadius: h / 2).fill()
                (number as NSString).draw(at: NSPoint(x: (w-size.width)/2, y: (h-size.height)/2), withAttributes: attrs)
                return true
            }
            attachment.bounds = NSRect(x: 0, y: 5-h/2, width: w, height: h)
            title.append(NSAttributedString(string: " "))
            title.append(NSAttributedString(attachment: attachment))
        }
        button.attributedTitle = title
        let colored = store.indicator == "color" && !count.isEmpty
        button.setAccessibilityLabel(colored ? "Bank Sinatra, ungelesene Buchungen" : "Bank Sinatra")
        button.toolTip = store.error.isEmpty ? "Geprüft " + (store.checked?.formatted(date: .omitted, time: .shortened) ?? "–") + (colored ? " · Ungelesene Buchungen" : "") : store.error
    }

    @objc func refresh() { store.refresh() }
    @objc func openSite() { if let url = store.base { NSWorkspace.shared.open(url) } }
    @objc func quit() { NSApp.terminate(nil) }

    @objc func preferences() {
        DispatchQueue.main.async { self.showPanel(settings: true) }
    }

    @objc func toggle() {
        guard let button = item.button else { return }
        let right = NSApp.currentEvent?.type == .rightMouseUp || NSApp.currentEvent?.modifierFlags.contains(.control) == true
        if panel.isShown { panel.close(); if !right { return } }
        if right {
            let menu = NSMenu()
            for (name, action) in [("Einstellungen …", #selector(preferences)), ("Aktualisieren", #selector(refresh)), ("Im Browser öffnen", #selector(openSite)),
                                   ("Bank Sinatra beenden", #selector(quit))] {
                menu.addItem(withTitle: name, action: action, keyEquivalent: "").target = self
            }
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: button.bounds.height), in: button)
            return
        }
        showPanel(settings: false)
    }

    private func showPanel(settings: Bool) {
        guard let button = item.button else { return }
        if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
        store.settings = settings
        store.visible = true
        store.refresh()
        if panel.contentViewController == nil { preparePanel() }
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
        store.settings = false
        panel.contentViewController = nil
        DispatchQueue.main.async { [weak self] in
            if self?.panel.contentViewController == nil { self?.preparePanel() }
        }
    }
}
