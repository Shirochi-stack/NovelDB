import NpiaCore
import NpiaSources
import SwiftUI

/// One entry point for every source: paste URLs, check the detected source, and set the
/// download options on one compact screen. Every option is saved immediately, the way the
/// desktop External dialog saves its `ext_*` keys (npia edits the main window keys).
struct AddURLView: View {
    @Environment(AppModel.self) private var model
    var onQueued: () -> Void = {}

    @State private var text = ""

    private var entries: [SourceInfo.Entry] {
        let typed = SourceInfo.entries(in: text)
        let seen = Set(typed.map { $0.url.absoluteString })
        return typed + model.cart.items.compactMap { URL(string: $0.url) }
            .filter { !seen.contains($0.absoluteString) }
            .map { SourceInfo.Entry(url: $0) }
    }
    private var urls: [URL] { Array(Set(entries.map(\.url))).sorted { $0.absoluteString < $1.absoluteString } }
    // A link is downloadable when any enabled site engine can try it: the script engines (novel-downloader
    // rules, WebToEpub) try sites that no list names, since WebToEpub also recognises some sites by their page.
    private var supported: [SourceInfo.Entry] { entries.filter { SiteEngineRouter.canTry($0.url, engines: model.settings.engines) } }
    private var source: SourceID? { supported.first.flatMap { SourceCatalog.adapterType(for: $0.url)?.id } }
    private var effective: SharedSettings { source.map { model.settings.effective(for: $0) } ?? model.settings.shared }

    var body: some View {
        Form {
            Section {
                TextField("Novel URL and optional chapters (one per line)", text: $text, axis: .vertical)
                    .lineLimit(1...4)
                    .textInputAutocapitalization(.never)
                    .keyboardType(.URL)
                    .autocorrectionDisabled()
                HStack {
                    PasteButton(payloadType: String.self) { strings in
                        guard let first = strings.first else { return }
                        Task { @MainActor in
                            text = text.isEmpty ? first : text + "\n" + first
                        }
                    }
                    .labelStyle(.titleAndIcon)
                    .controlSize(.small)
                    Spacer()
                    if !text.isEmpty {
                        Button("Clear", role: .destructive) { text = "" }
                            .controlSize(.small)
                    }
                }
            } footer: {
                detectionSummary
                Text("Add 4, 4-7 or 4,7 after a URL to choose chapters for that download.")
            }

            if !model.cart.items.isEmpty {
                Section {
                    NavigationLink {
                        LinkCartView()
                    } label: {
                        HStack(spacing: 12) {
                            Image("HalgakosCart").resizable().scaledToFit().frame(width: 36, height: 36)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Link cart (\(model.cart.items.count))")
                                Text("Books from the Catalog tab; Download queues them too")
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }

            Section {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Format").font(.caption).foregroundStyle(.secondary)
                    FlowLayout(spacing: 8) {
                        ForEach(OutputFormat.allCases, id: \.self) { format in
                            ChipToggle(title: format.label, isOn: formatBinding(format))
                        }
                    }
                    if effective.formats.contains(.folder) || effective.formats.contains(.zip) {
                        Picker("Image layout", selection: Binding(
                            get: { model.settings.images.webtoonExport ?? false },
                            set: { model.settings.images.webtoonExport = $0 }
                        )) {
                            Text("Manga").tag(false)
                            Text("Webtoon").tag(true)
                        }
                        .pickerStyle(.segmented)
                        if model.settings.images.webtoonExport == true {
                            NavigationLink("Stitching settings") { ImageSettingsForm(stitchingOnly: true) }
                        }
                    }
                    if effective.formats.contains(.txt) {
                        Toggle("Separate TXT files", isOn: overridable(\.separateTXT, \.separateTXT))
                            .font(.subheadline)
                    }
                }
                FlowLayout(spacing: 20) {
                    CompactStepper(title: "Threads", value: overridable(\.threads, \.threads), range: 1...16)
                    CompactStepper(title: "Image Workers", value: sharedOnly(\.imageWorkers), range: 1...16)
                }
                HStack(spacing: 8) {
                    Text("Rate Limiting").font(.subheadline)
                    CompactDecimal(title: "Min", value: overridable(\.intervalMin, \.intervalMin))
                    CompactDecimal(title: "Max", value: overridable(\.intervalMax, \.intervalMax))
                    Text("s").font(.caption).foregroundStyle(.secondary)
                    Spacer(minLength: 0)
                }
                // One box each, typed like pages in a print dialog (4 or 4-7), so both fit on a row.
                FlowLayout(spacing: 14) {
                    HStack(spacing: 6) {
                        Text("Chapter range").font(.subheadline)
                        CompactRange(placeholder: "all, 4-7, 4,7", from: rangeBinding(\.rangeFrom, \.rangeFrom),
                                     to: rangeBinding(\.rangeTo, \.rangeTo), list: sharedOnly(\.rangeList))
                    }
                    HStack(spacing: 6) {
                        ChipToggle(title: "Auto purchase", isOn: sharedOnly(\.autoPurchase))
                        CompactRange(placeholder: "4, 4-7, 4,7", from: sharedOnly(\.purchaseFrom), to: sharedOnly(\.purchaseTo),
                                     list: sharedOnly(\.purchaseList))
                            .disabled(!model.settings.shared.autoPurchase)
                            .opacity(model.settings.shared.autoPurchase ? 1 : 0.4)
                    }
                }
                if model.settings.shared.autoPurchase {
                    if model.settings.shared.purchaseRange == nil {
                        Text("Auto purchase needs its chapters, such as 4, 4-7 or 4,7.")
                            .font(.caption).foregroundStyle(.red)
                    } else {
                        Text("Locked chapters \(ChapterRangeText.named(from: model.settings.shared.purchaseFrom, to: model.settings.shared.purchaseTo, list: model.settings.shared.purchaseList)) are unlocked with free tickets first (a gift, then wait-for-free). Never pays. kpage only for now.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                FlowLayout(spacing: 8) {
                    ChipToggle(title: "Skip paid", isOn: sharedOnly(\.skipPaid))
                    ChipToggle(title: "Number chapters", isOn: overridable(\.numberChapters, \.numberChapters))
                    ChipToggle(title: "Generate on stop", isOn: sharedOnly(\.generateOnStop))
                    ChipToggle(title: "Use Cache", isOn: overridable(\.useCache, \.useCache))
                    ChipToggle(title: "Cache Images", isOn: overridable(\.cacheImages, \.cacheImages))
                    // The npia chips stay in place whatever is typed, so they can be set before a link is pasted.
                    ChipToggle(title: "Download Author Notices", isOn: settingsBinding(\.npia.includeNotices))
                    ChipToggle(title: "Browser fallback", isOn: settingsBinding(\.npia.useBrowserFallback))
                }
            } header: {
                Text(source.map { "Download settings (\($0.rawValue))" } ?? "Download settings")
            }

            if let source {
                sourceSection(source)
            }

            Section {
                Button {
                    queue()
                } label: {
                    Label {
                        Text(supported.count > 1 ? "Download \(supported.count) books" : "Download")
                    } icon: {
                        Image("HalgakosDownload").renderingMode(.original)
                            .resizable().scaledToFit().frame(width: 24, height: 24)
                    }
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(supported.isEmpty)
            }
        }
        .themedBackground()
        .environment(\.defaultMinListRowHeight, 34)
        .scrollDismissesKeyboard(.interactively)
        .navigationTitle("Add")
        .onAppear { takePendingText() }
        .onChange(of: model.pendingAddText) { takePendingText() }
    }

    private func takePendingText() {
        guard let pending = model.pendingAddText else { return }
        model.pendingAddText = nil
        text = text.isEmpty ? pending : text + "\n" + pending
    }

    // MARK: Bindings that save straight into the app settings

    private func overridable<T>(_ sharedPath: WritableKeyPath<SharedSettings, T>, _ overridePath: WritableKeyPath<SharedOverrides, T?>) -> Binding<T> {
        let source = source
        return Binding(
            get: { effective[keyPath: sharedPath] },
            set: { model.settings.setShared(sharedPath, overridePath, $0, for: source) }
        )
    }

    private func sharedOnly<T>(_ path: WritableKeyPath<SharedSettings, T>) -> Binding<T> {
        Binding(get: { model.settings.shared[keyPath: path] }, set: { model.settings.shared[keyPath: path] = $0 })
    }

    private func rangeBinding(_ sharedPath: WritableKeyPath<SharedSettings, Int?>, _ overridePath: WritableKeyPath<SharedOverrides, Int?>) -> Binding<Int?> {
        let source = source
        return Binding(
            get: { effective[keyPath: sharedPath] },
            set: { model.settings.setRange(sharedPath, overridePath, $0, for: source) }
        )
    }

    /// At least one format stays selected; order follows `OutputFormat.allCases`.
    private func formatBinding(_ format: OutputFormat) -> Binding<Bool> {
        let formats = overridable(\.formats, \.formats)
        return Binding(
            get: { formats.wrappedValue.contains(format) },
            set: { on in
                let current = formats.wrappedValue
                if on {
                    formats.wrappedValue = OutputFormat.allCases.filter { current.contains($0) || $0 == format }
                } else if current.count > 1 {
                    formats.wrappedValue = current.filter { $0 != format }
                }
            }
        )
    }

    private func settingsBinding<T>(_ path: WritableKeyPath<AppSettings, T>) -> Binding<T> {
        Binding(get: { model.settings[keyPath: path] }, set: { model.settings[keyPath: path] = $0 })
    }

    // MARK: Sections

    @ViewBuilder
    private var detectionSummary: some View {
        if urls.isEmpty {
            Text("Paste a book page or chapter list URL. The source is detected automatically.")
        } else {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(urls.filter { !supported.map(\.url).contains($0) }, id: \.self) { url in
                    Label(SiteOptOuts.matches(url) ? SiteOptOuts.message : "Not supported: \(url.host ?? url.absoluteString)",
                          systemImage: "xmark.circle")
                        .foregroundStyle(.red)
                }
                // No site list names these, so only the script engines will try them.
                ForEach(urls.filter { supported.map(\.url).contains($0) && SourceCatalog.adapterType(for: $0) == nil }, id: \.self) { url in
                    Label("\(url.host ?? url.absoluteString) is on no engine's site list; the site engines will still try it",
                          systemImage: "questionmark.circle")
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    @ViewBuilder
    private func sourceSection(_ source: SourceID) -> some View {
        let groups = SourceInfo.groups(for: source)
        if !groups.isEmpty {
            Section("\(source.rawValue) options") {
                FlowLayout(spacing: 8) {
                    ForEach(groups, id: \.self) { group in
                        switch group {
                        case .kpage:
                            ChipToggle(title: "Skip last page", isOn: settingsBinding(\.sources.kpage.skipLastPage))
                            ChipToggle(title: "Keep filler", isOn: settingsBinding(\.sources.kpage.keepFiller))
                            ChipToggle(title: "Dedupe images", isOn: settingsBinding(\.sources.kpage.dedupeImages))
                            // Novels served as page images: their text pages are read into text.
                            ChipToggle(title: "OCR novel pages", isOn: settingsBinding(\.sources.kpage.ocrPages))
                            if model.settings.sources.kpage.ocrPages {
                                ChipToggle(title: "Remove title card", isOn: settingsBinding(\.sources.kpage.ocrTitleCard))
                            }
                        case .ntkCover:
                            ChipToggle(title: "Prefer source cover", isOn: settingsBinding(\.sources.ntkNpiaCover))
                        case .koboLayout:
                            ChipToggle(title: "Horizontal Japanese text", isOn: settingsBinding(\.sources.koboHorizontalLayout))
                        }
                    }
                }
                if groups.contains(.kpage), model.settings.sources.kpage.dedupeImages {
                    CompactStepper(title: "Leading images to compare", value: settingsBinding(\.sources.kpage.dedupeLeadingImages), range: 1...10)
                }
                if groups.contains(.kpage), model.settings.sources.kpage.ocrPages {
                    OcrModelOptions()
                }
            }
        }
    }

    private func queue() {
        let settings = model.settings
        model.enqueueEntries(supported) { _ in settings }
        model.cart.removeAll(Set(supported.map { $0.url.absoluteString }))
        text = ""
        onQueued()
    }
}

/// The books in the link cart; swipe one to remove it.
struct LinkCartView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        List {
            if model.cart.items.isEmpty {
                // The card buttons' artwork next to the sentence (a resizable image cannot sit inside a Text).
                Label {
                    Text("The cart is empty. Tap the download button on a card in the Catalog tab to add a book.")
                        .foregroundStyle(.secondary)
                } icon: {
                    Image("HalgakosDownload").resizable().scaledToFit().frame(width: 28, height: 28)
                }
            }
            ForEach(model.cart.items) { item in
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title.isEmpty ? item.url : item.title).lineLimit(1)
                    Text([item.source, URL(string: item.url)?.host ?? ""].filter { !$0.isEmpty }.joined(separator: " \u{00B7} "))
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                .swipeActions {
                    Button("Remove", role: .destructive) { model.cart.remove(item.url) }
                }
            }
        }
        .themedBackground()
        .navigationTitle("Link cart")
        .toolbar {
            if !model.cart.items.isEmpty {
                Button("Clear cart", role: .destructive) {
                    model.cart.clear()
                    dismiss()
                }
            }
        }
    }
}
