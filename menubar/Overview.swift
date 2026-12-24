import SwiftUI
import CryptoKit

struct Amount: Decodable {
    let value: Decimal

    init(_ value: Decimal) { self.value = value }

    init(from decoder: Decoder) throws {
        let field = try decoder.singleValueContainer()
        if let number = try? field.decode(Decimal.self) { value = number; return }
        let text = try field.decode(String.self)
        guard let number = Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")) else {
            throw DecodingError.dataCorruptedError(in: field, debugDescription: "Invalid amount")
        }
        value = number
    }
}

struct Money: Decodable {
    let amount: Amount
    let currency: String
    var value: Decimal { amount.value }
    @MainActor private static var formatters = [String: NumberFormatter]()
    @MainActor static func resetFormatters() { formatters.removeAll() }

    @MainActor var text: String {
        // NumberFormatter honors the separate macOS number-format override.
        let formatter: NumberFormatter
        if let cached = Self.formatters[currency] {
            formatter = cached
        } else {
            formatter = NumberFormatter()
            formatter.locale = .autoupdatingCurrent
            formatter.numberStyle = .currency
            formatter.currencyCode = currency
            Self.formatters[currency] = formatter
        }
        return formatter.string(from: value as NSDecimalNumber) ?? "–"
    }
}

struct Entry: Decodable {
    let key, name, booking_date, currency: String
    let amount: Amount
    let booked: Bool
}

struct Account: Decodable {
    let key, name, section: String
    let updated: String?
    let balances: [Money]
    let unread: Int
    let preview: [Entry]
}

struct Category: Decodable {
    let path: [String]
    let balances: [Money]
}

struct Profile: Decodable {
    var monthly: [Category]? = nil
    let name: String
    let badge: Bool
    let accounts: [Account]
    var count: Int { accounts.reduce(0) { $0 + $1.unread } }
    var sections: [String] {
        var seen = Set<String>()
        return accounts.map(\.section).filter { seen.insert($0).inserted }
    }
}

struct Overview: Decodable {
    let version: Int
    let profiles: [Profile]
    let next_at: Double?
}

extension Array where Element == Account {
    var totals: [Money] {
        var sums = [String: Decimal]()
        for balance in flatMap(\.balances) { sums[balance.currency, default: 0] += balance.value }
        let currencies = sums.keys.sorted()
        let primary = sums["EUR"] != nil ? "EUR" : currencies.first
        return currencies.filter { sums[$0] != 0 || $0 == primary }
            .map { Money(amount: Amount(sums[$0]!), currency: $0) }
    }
}

final class Transport: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

@MainActor final class Store: ObservableObject {
    @Published var profiles = [Profile]()
    @Published var selected = 0 {
        didSet {
            if profiles.indices.contains(selected) {
                UserDefaults.standard.set(foldKey(profiles[selected].name, ""), forKey: "profile")
            }
        }
    }
    @Published var folds = UserDefaults.standard.dictionary(forKey: "sections") as? [String: Bool] ?? [:] {
        didSet { UserDefaults.standard.set(folds, forKey: "sections") }
    }
    @Published var unreadOnly = false
    @Published var busy = false
    @Published var error = ""
    @Published var notice = ""
    @Published var checked: Date?
    @Published var next: Date?
    @Published var retry: Date?
    var visible = false { didSet { if !visible { pending = false } } }
    @Published var settings = false
    @Published var display = UserDefaults.standard.string(forKey: "display") ?? "none" {
        didSet {
            UserDefaults.standard.set(display, forKey: "display")
            updateTitle()
            if display == "category" && profile?.monthly == nil { refresh() }
        }
    }
    @Published var indicator = UserDefaults.standard.string(forKey: "indicator") ?? "number" {
        didSet { UserDefaults.standard.set(indicator, forKey: "indicator"); updateTitle() }
    }
    @Published private var sources = UserDefaults.standard.dictionary(forKey: "sources") as? [String: String] ?? [:]
    var source: String {
        get { sources[foldKey(profile?.name ?? "", display)] ?? "" }
        set {
            guard let profile else { return }
            sources[foldKey(profile.name, display)] = newValue
            UserDefaults.standard.set(sources, forKey: "sources")
            updateTitle()
        }
    }
    var updateTitle: () -> Void = {}
    var unread = ""
    @Published var pinned = UserDefaults.standard.string(forKey: "menuProfile") ?? "" {
        didSet {
            UserDefaults.standard.set(pinned, forKey: "menuProfile")
            updateTitle()
        }
    }
    private var backgroundProfile: Profile?
    var profile: Profile? {
        profiles.first { foldKey($0.name, "") == pinned } ?? backgroundProfile
    }

    private func publishTitle(_ available: [Profile], selectedIndex: Int) {
        if pinned.isEmpty {
            // Migrate a unique existing source even if the last viewed profile changed.
            let matches = available.filter { sources[foldKey($0.name, display)] != nil }
            let initial = matches.count == 1 ? matches[0] : available[selectedIndex]
            pinned = foldKey(initial.name, "")
        }
        backgroundProfile = available.first { foldKey($0.name, "") == pinned }
        updateTitle()
        backgroundProfile = nil
    }

    private var failures: Int32 = 0
    private var timer: Timer?
    private var pending = false
    var base: URL? {
        guard let raw = UserDefaults.standard.string(forKey: "ServerURL"), let url = URL(string: raw),
              url.scheme?.lowercased() == "https", url.host?.isEmpty == false, url.user == nil, url.password == nil,
              url.query == nil, url.fragment == nil else { return nil }
        return url
    }
    private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.timeoutIntervalForResource = 20
        return URLSession(configuration: config, delegate: Transport(), delegateQueue: nil)
    }()

    func foldKey(_ profile: String, _ section: String) -> String {
        SHA256.hash(data: Data("\(profile)\u{0}\(section)".utf8)).withUnsafeBytes { Data($0).base64EncodedString() }
    }

    func request(_ url: URL, keys: [String]? = nil) async throws -> Data {
        var request = URLRequest(url: url)
        if let keys {
            request.httpMethod = "POST"
            request.setValue("1", forHTTPHeaderField: "X-Bank-Sinatra")
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: ["keys": keys, "previous": false, "read": true])
        }
        let (data, response) = try await session.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw NSError(domain: "HTTP", code: code) }
        return data
    }

    func refresh(mark keys: [String]? = nil, keepNotice: Bool = false) {
        guard !busy else { if keys == nil { pending = true }; return }
        timer?.invalidate()
        retry = nil
        guard let base else { profiles = []; error = "HTTPS-Adresse fehlt"; updateTitle(); return }
        busy = true
        if !keepNotice { notice = "" }
        let interactive = visible
        Task { [self] in
            if let keys {
                do { _ = try await request(base.appending(path: "api/v1/read"), keys: keys) }
                catch { notice = (error as NSError).domain == "HTTP" && (error as NSError).code == 409 ? "Konflikt beim Speichern · Bitte erneut prüfen" : "Lesestatus nicht bestätigt" }
            }
            var until: Int64 = -1
            do {
                var url = base.appending(path: "api/v1/overview")
                if display == "category" { url.append(queryItems: [URLQueryItem(name: "categories", value: "month")]) }
                if interactive { url.append(queryItems: [URLQueryItem(name: "unread", value: "all")]) }
                let data = try await request(url)
                let result = try JSONDecoder().decode(Overview.self, from: data)
                guard result.version == 1, !result.profiles.isEmpty else { throw URLError(.cannotParseResponse) }
                profiles = visible && interactive ? result.profiles : []
                let saved = UserDefaults.standard.string(forKey: "profile")
                let index = result.profiles.firstIndex { foldKey($0.name, "") == saved } ?? 0
                if !profiles.isEmpty { selected = index }
                failures = 0
                error = ""
                checked = Date()
                next = result.next_at.map(Date.init(timeIntervalSince1970:))
                if let next { until = Int64(max(0, next.timeIntervalSinceNow)) }
                let counts = result.profiles.filter(\.badge).map { Int32(clamping: $0.count) }
                let count = counts.withUnsafeBufferPointer { bank_badge($0.baseAddress, $0.count) }
                unread = count == 100 ? "99+" : count == 0 ? "" : count.formatted()
                publishTitle(result.profiles, selectedIndex: index)
            } catch {
                failures += 1
                profiles = []
                next = nil
                self.error = (error as NSError).domain == "HTTP" && (error as NSError).code == 403 ? "Zugriff verweigert" : "Aktualisierung fehlgeschlagen"
                updateTitle()
            }
            busy = false
            let delay = TimeInterval(bank_delay(until, failures))
            retry = Date().addingTimeInterval(delay)
            timer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
                Task { @MainActor in self?.refresh() }
            }
            timer?.tolerance = 10
            if pending { pending = false; refresh(keepNotice: true) }
        }
    }
}
