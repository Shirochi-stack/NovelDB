import NpiaCore
import NpiaSources
import NpiaUpdate
import NpiaWebEngine
import SwiftUI
import UniformTypeIdentifiers

struct SettingsView: View {
    var body: some View {
        List {
            Section("Downloads") {
                NavigationLink { SharedSettingsForm() } label: { Label("General", systemImage: "slider.horizontal.3") }
                NavigationLink { SourceOverridesList() } label: { Label("Per-source overrides", systemImage: "square.stack.3d.up") }
                NavigationLink { SourceOptionsForm() } label: { Label("Source options", systemImage: "puzzlepiece") }
                NavigationLink { SiteEnginesForm() } label: { Label("Site engines", systemImage: "arrow.triangle.branch") }
                NavigationLink { NpiaSettingsForm() } label: { Label("npia login", systemImage: "person.crop.circle") }
                NavigationLink { KpageLoginForm() } label: { Label("kpage login", systemImage: "person.badge.key") }
                NavigationLink { EnterAppView() } label: { Label("Enter App", systemImage: "key") }
            }
            Section("Output") {
                NavigationLink { ImageSettingsForm() } label: { Label("Images", systemImage: "photo") }
                NavigationLink { TextSettingsForm() } label: { Label("Text and PDF", systemImage: "doc.text") }
            }
            Section("Sharing") {
                NavigationLink { UploadSettingsForm() } label: { Label("Upload", systemImage: "icloud.and.arrow.up") }
            }
            Section("App") {
                NavigationLink { AdvancedSettingsForm() } label: { Label("Advanced", systemImage: "gearshape.2") }
                NavigationLink { AppearanceSettingsForm() } label: { Label("Appearance", systemImage: "paintpalette") }
                NavigationLink { CatalogSiteForm() } label: { Label("Catalog site", systemImage: "books.vertical") }
                NavigationLink { BrowserSettingsForm() } label: { Label("Browser", systemImage: "globe") }
                NavigationLink { BackgroundSettingsForm() } label: { Label("Screen and background", systemImage: "moon.zzz") }
                NavigationLink { AppUpdatesForm() } label: { Label("App updates", systemImage: "arrow.down.app") }
                NavigationLink { ConfigTransferView() } label: { Label("Import / export", systemImage: "arrow.up.arrow.down") }
            }
        }
        .themedBackground()
        .navigationTitle("Settings")
    }
}

struct AdvancedSettingsForm: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        Form {
            Section {
                Toggle("Chapter timing", isOn: $model.settings.shared.chapterTiming)
            } header: {
                Text("Debug")
            } footer: {
                Text("Adds the scrape duration to each chapter log. The final log includes the total download, file generation, and upload time.")
            }
        }
        .themedBackground()
        .navigationTitle("Advanced")
    }
}

// MARK: - General

struct SharedSettingsForm: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        Form {
            Section("Output") {
                FormatPicker(formats: $model.settings.shared.formats)
                Picker("File names", selection: $model.settings.shared.namingMode) {
                    Text("Title").tag(NamingMode.title)
                    Text("Book ID").tag(NamingMode.id)
                }
                Toggle("Separate TXT files", isOn: $model.settings.shared.separateTXT)
                Toggle("Number chapters", isOn: $model.settings.shared.numberChapters)
            }
            Section {
                LabeledContent("Chapter range") {
                    CompactRange(placeholder: "all, 4-7, 4,7", from: $model.settings.shared.rangeFrom, to: $model.settings.shared.rangeTo,
                                 list: $model.settings.shared.rangeList, width: 130)
                }
                Toggle("Auto purchase", isOn: $model.settings.shared.autoPurchase)
                if model.settings.shared.autoPurchase {
                    LabeledContent("Chapters to purchase") {
                        CompactRange(placeholder: "4, 4-7, 4,7", from: $model.settings.shared.purchaseFrom, to: $model.settings.shared.purchaseTo,
                                     list: $model.settings.shared.purchaseList, width: 130)
                    }
                }
                Toggle("Skip paid", isOn: $model.settings.shared.skipPaid)
                Toggle("Generate on stop", isOn: $model.settings.shared.generateOnStop)
            } header: {
                Text("Chapters")
            } footer: {
                Text("One chapter (4), a range (4-7) or a list (4,7). A download of a range is named after it, such as \"Title (4-7)\", so it never replaces the whole book. Auto purchase unlocks the locked chapters in its range with the account's free tickets before downloading them: a gift ticket first, then wait-for-free, then tickets you already hold. It never pays. kpage only for now.")
            }
            Section("Speed (external downloader)") {
                Stepper("Threads: \(model.settings.shared.threads)", value: $model.settings.shared.threads, in: 1...16)
                Stepper("Image Workers: \(model.settings.shared.imageWorkers)", value: $model.settings.shared.imageWorkers, in: 1...16)
                DecimalField(title: "Rate Limiting Min (s)", value: $model.settings.shared.intervalMin)
                DecimalField(title: "Rate Limiting Max (s)", value: $model.settings.shared.intervalMax)
                Stepper("Retries: \(model.settings.shared.maxRetries)", value: $model.settings.shared.maxRetries, in: 0...30)
                Stepper("Downloads at once: \(model.maxConcurrentJobs)", value: $model.maxConcurrentJobs, in: 1...3)
            }
            Section {
                Stepper("Request timeout: \(model.settings.shared.requestTimeoutSeconds) s", value: $model.settings.shared.requestTimeoutSeconds, in: 10...600, step: 10)
                Stepper("Page load wait: \(model.settings.shared.pageLoadTimeoutSeconds) s", value: $model.settings.shared.pageLoadTimeoutSeconds, in: 10...600, step: 10)
            } header: {
                Text("Network")
            } footer: {
                Text("Minimum wait for a server or a page. Sources that need longer keep their own.")
            }
            Section("Cache") {
                Toggle("Use Cache", isOn: $model.settings.shared.useCache)
                Toggle("Cache Images", isOn: $model.settings.shared.cacheImages)
            }
        }
        .themedBackground()
        .navigationTitle("General")
    }
}

// MARK: - Per-source overrides

struct SourceOverridesList: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        List(SourceID.allCases, id: \.self) { source in
            NavigationLink {
                SourceOverrideForm(source: source)
            } label: {
                HStack {
                    Text(source.rawValue)
                    Spacer()
                    if let count = overrideCount(source), count > 0 {
                        Text("\(count) changed").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .themedBackground()
        .navigationTitle("Per-source overrides")
    }

    private func overrideCount(_ source: SourceID) -> Int? {
        guard let value = model.settings.overrides[source.rawValue] else { return nil }
        let fields: [Bool] = [
            value.threads != nil, value.intervalMin != nil, value.intervalMax != nil, value.formats != nil,
            value.rangeFrom != nil, value.rangeTo != nil, value.useCache != nil, value.cacheImages != nil,
            value.numberChapters != nil, value.separateTXT != nil,
        ]
        return fields.filter { $0 }.count
    }
}

struct SourceOverrideForm: View {
    @Environment(AppModel.self) private var model
    let source: SourceID

    private var overrides: Binding<SharedOverrides> {
        Binding(
            get: { model.settings.overrides[source.rawValue] ?? SharedOverrides() },
            set: { model.settings.overrides[source.rawValue] = $0.isEmpty ? nil : $0 }
        )
    }

    var body: some View {
        let shared = model.settings.shared
        Form {
            Section {
                OverrideRow(title: "Formats", value: overrides.formats, shared: shared.formats, describe: { $0.map { $0.rawValue.uppercased() }.joined(separator: ", ") }) { binding in
                    FormatPicker(formats: binding)
                }
                OverrideRow(title: "Threads", value: overrides.threads, shared: shared.threads, describe: { "\($0)" }) { binding in
                    Stepper("\(binding.wrappedValue)", value: binding, in: 1...16)
                }
                OverrideRow(title: "Rate Limiting Min", value: overrides.intervalMin, shared: shared.intervalMin, describe: { "\($0) s" }) { binding in
                    DecimalField(title: "Seconds", value: binding)
                }
                OverrideRow(title: "Rate Limiting Max", value: overrides.intervalMax, shared: shared.intervalMax, describe: { "\($0) s" }) { binding in
                    DecimalField(title: "Seconds", value: binding)
                }
                OverrideRow(title: "From chapter", value: overrides.rangeFrom, shared: shared.rangeFrom ?? 1, describe: { "\($0)" }) { binding in
                    Stepper("\(binding.wrappedValue)", value: binding, in: 1...100_000)
                }
                OverrideRow(title: "To chapter", value: overrides.rangeTo, shared: shared.rangeTo ?? 1, describe: { "\($0)" }) { binding in
                    Stepper("\(binding.wrappedValue)", value: binding, in: 1...100_000)
                }
                OverrideRow(title: "Use Cache", value: overrides.useCache, shared: shared.useCache, describe: onOff) { binding in
                    Toggle("Enabled", isOn: binding)
                }
                OverrideRow(title: "Cache Images", value: overrides.cacheImages, shared: shared.cacheImages, describe: onOff) { binding in
                    Toggle("Enabled", isOn: binding)
                }
                OverrideRow(title: "Number chapters", value: overrides.numberChapters, shared: shared.numberChapters, describe: onOff) { binding in
                    Toggle("Enabled", isOn: binding)
                }
                OverrideRow(title: "Separate TXT files", value: overrides.separateTXT, shared: shared.separateTXT, describe: onOff) { binding in
                    Toggle("Enabled", isOn: binding)
                }
            } footer: {
                Text("Switched-off rows follow General settings.")
            }
            if model.settings.overrides[source.rawValue] != nil {
                Section {
                    Button("Reset \(source.rawValue) to shared", role: .destructive) {
                        model.settings.overrides[source.rawValue] = nil
                    }
                }
            }
        }
        .themedBackground()
        .navigationTitle(source.rawValue)
    }

    private func onOff(_ value: Bool) -> String { value ? "on" : "off" }
}

// MARK: - Source options

struct SourceOptionsForm: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        Form {
            Section("kpage") {
                Toggle("Skip last page", isOn: $model.settings.sources.kpage.skipLastPage)
                Toggle("Keep filler", isOn: $model.settings.sources.kpage.keepFiller)
                Toggle("Dedupe images", isOn: $model.settings.sources.kpage.dedupeImages)
                Stepper("Leading images to compare: \(model.settings.sources.kpage.dedupeLeadingImages)", value: $model.settings.sources.kpage.dedupeLeadingImages, in: 1...10)
                    .disabled(!model.settings.sources.kpage.dedupeImages)
                Toggle("OCR novel pages", isOn: $model.settings.sources.kpage.ocrPages)
                if model.settings.sources.kpage.ocrPages {
                    Toggle("Remove title card", isOn: $model.settings.sources.kpage.ocrTitleCard)
                    let custom = !model.settings.sources.kpage.ocrCustomModel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    Picker("OCR model", selection: Binding(
                        get: { OcrModels.keys.contains(model.settings.sources.kpage.ocrModel) ? model.settings.sources.kpage.ocrModel : OcrModels.defaultKey },
                        set: { model.settings.sources.kpage.ocrModel = $0 })) {
                        ForEach(OcrModels.keys, id: \.self) { Text(OcrModels.label($0)).tag($0) }
                    }
                    .disabled(custom)
                    TextField("Custom model id (Hugging Face owner/name)", text: $model.settings.sources.kpage.ocrCustomModel)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                }
            }
            Section("ntk") {
                Toggle("Prefer source cover", isOn: $model.settings.sources.ntkNpiaCover)
            }
            Section("kobo") {
                Toggle("Horizontal Japanese text (kobo)", isOn: $model.settings.sources.koboHorizontalLayout)
            }
            Section {
                Picker("Chinese script", selection: $model.settings.sources.twkanScript) {
                    Text("Traditional (繁體)").tag(ChineseScript.traditional)
                    Text("Simplified (简体)").tag(ChineseScript.simplified)
                }
            } header: {
                Text("twkan")
            } footer: {
                Text("twkan.com serves Traditional Chinese. Simplified converts the downloaded book.")
            }
        }
        .themedBackground()
        .navigationTitle("Source options")
    }
}

// MARK: - Site engines

/// The engines a link tries in order, and the opt-in updates of the two rule engines.
struct SiteEnginesForm: View {
    @Environment(AppModel.self) private var model
    @State private var importingEngine = false
    @State private var confirmingEngine = false
    @State private var pendingEngine: URL?
    @State private var importedEngines = CustomEngines.list()
    @State private var importMessage: String?

    var body: some View {
        @Bindable var model = model
        List {
            Section {
                ForEach(model.settings.engines.fullOrder(), id: \.self) { engine in
                    SiteEngineRow(engine: engine)
                }
                .onMove { source, destination in
                    var order = model.settings.engines.fullOrder()
                    order.move(fromOffsets: source, toOffset: destination)
                    model.settings.engines.order = order
                }
                Button("Default order") { model.settings.engines.resetOrder() }
                    .disabled(model.settings.engines.order == SiteEngine.allCases && model.settings.engines.disabled.isEmpty)
            } header: {
                Text("Order")
            } footer: {
                Text("Each link tries these in order until one finds chapters. Tap Edit to drag them into a new order, and switch an engine off to skip it; one engine always stays on. When a built-in scraper owns a site, the other engines only follow it for sites they list.")
            }
            Section {
                Toggle("Dynamic priority", isOn: $model.settings.engines.dynamicPriority)
            } footer: {
                Text("A link no built-in scraper owns goes only to the engines that list its site, then the generic fallback. Off: it tries every engine that is on, in order.")
            }
            Section {
                ForEach(importedEngines, id: \.id) { engine in
                    HStack {
                        VStack(alignment: .leading) {
                            Text(engine.label)
                            if engine.everywhere {
                                Text("\(engine.fileName) · any site, asked last").font(.caption)
                            } else if !engine.sites.isEmpty {
                                Text(engine.sites.joined(separator: ", ")).font(.caption)
                            }
                        }
                        Spacer()
                        Button("Remove", role: .destructive) {
                            do {
                                try CustomEngines.remove(engine.id)
                                importedEngines = CustomEngines.list()
                            } catch { importMessage = error.localizedDescription }
                        }
                        .buttonStyle(.borderless)
                    }
                }
                Button("Add custom engine…") { importingEngine = true }
            } header: {
                Text("Custom engines")
            } footer: {
                Text("Import a Python engine, a ZIP with one Python engine, a userscript (.user.js), or the Tako Chrome ZIP. A userscript reads a link in a hidden page; one that matches every site is asked last, after the generic fallback.")
            }
            Section {
                Toggle("Update the novel-downloader rules automatically", isOn: $model.settings.engines.novelDownloaderAutoUpdate)
                Toggle("Update the WebToEpub parsers automatically", isOn: $model.settings.engines.webtoepubAutoUpdate)
                Toggle("Update the LNReader plugins automatically", isOn: $model.settings.engines.lnreaderAutoUpdate)
                Toggle("Update the HaruNeko websites automatically", isOn: $model.settings.engines.harunekoAutoUpdate)
                Toggle("Update the lightnovel-crawler sources automatically", isOn: $model.settings.engines.lncrawlAutoUpdate)
                Toggle("Update the FanFicFare adapters automatically", isOn: $model.settings.engines.fanficfareAutoUpdate)
                Toggle("Update the gallery-dl extractors automatically", isOn: $model.settings.engines.gallerydlAutoUpdate)
                Button {
                    Task { await model.checkEngineUpdates(automatic: false) }
                } label: {
                    HStack {
                        Text(model.checkingEngineUpdates ? "Checking..." : "Check for updates now")
                        if model.checkingEngineUpdates {
                            Spacer()
                            ProgressView()
                        }
                    }
                }
                .disabled(model.checkingEngineUpdates)
                ForEach(RuleEngine.allCases, id: \.self) { engine in
                    if let text = model.engineUpdateMessages[engine] {
                        Text(text).font(.caption).foregroundStyle(.secondary)
                    }
                }
            } header: {
                Text("Updates")
            } footer: {
                Text("Both are on by default and checked once a day. Updates come from NovelDB's GitHub releases, where a daily job rebuilds each engine from its official repository and checks that it loads before publishing it. A downloaded update that fails to load is set aside and the built-in copy is used.")
            }
            Section("In use") {
                ForEach(RuleEngine.allCases, id: \.self) { engine in
                    LabeledContent(engine.title, value: model.engineBundleLabels[engine] ?? "...")
                }
            }
            Section("Credits") {
                Text("novel-downloader by the 404 Novel Project (AGPL-3.0)")
                Link("github.com/404-novel-project/novel-downloader", destination: URL(string: "https://github.com/404-novel-project/novel-downloader")!)
                Text("WebToEpub by David Teviotdale and contributors (GPL-3.0)")
                Link("github.com/dteviot/WebToEpub", destination: URL(string: "https://github.com/dteviot/WebToEpub")!)
            }
        }
        .themedBackground()
        .navigationTitle("Site engines")
        .fileImporter(isPresented: $importingEngine, allowedContentTypes: [.zip, .plainText, .data]) { result in
            do {
                pendingEngine = try result.get()
                confirmingEngine = true
            } catch { importMessage = error.localizedDescription }
        }
        .confirmationDialog("Add a custom engine", isPresented: $confirmingEngine) {
            Button("Add") {
                guard let file = pendingEngine else { return }
                pendingEngine = nil
                let accessed = file.startAccessingSecurityScopedResource()
                defer { if accessed { file.stopAccessingSecurityScopedResource() } }
                do {
                    if let bundled = try CustomEngines.add(file) {
                        _ = model.settings.engines.setEnabled(bundled, true)
                        importMessage = bundled.title + " enabled."
                    } else {
                        _ = model.settings.engines.setEnabled(.custom, true)
                        importedEngines = CustomEngines.list()
                    }
                } catch { importMessage = error.localizedDescription }
            }
            Button("Cancel", role: .cancel) { pendingEngine = nil }
        } message: {
            Text(pendingEngine?.pathExtension.lowercased() == "js"
                 ? "A userscript runs in the app’s own pages on the links you send it, signed in as you are there, and may make requests through the app. Only add scripts you trust."
                 : "Python engines run with the app’s access to your downloads and logins. Only add engines you trust.")
        }
        .alert("Custom engines", isPresented: Binding(
            get: { importMessage != nil }, set: { if !$0 { importMessage = nil } }
        )) {
            Button("OK") { importMessage = nil }
        } message: {
            Text(importMessage ?? "")
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) { EditButton() }
        }
        .task { await model.refreshEngineBundles() }
    }
}

private struct SiteEngineRow: View {
    @Environment(AppModel.self) private var model
    let engine: SiteEngine

    var body: some View {
        let engines = model.settings.engines
        let position = (engines.fullOrder().firstIndex(of: engine) ?? 0) + 1
        Toggle(isOn: Binding(
            get: { model.settings.engines.isEnabled(engine) },
            set: { on in model.settings.engines.setEnabled(engine, on) }
        )) {
            VStack(alignment: .leading, spacing: 2) {
                Text("\(position). \(engine.title)")
                Text(engine.hint).font(.caption).foregroundStyle(.secondary)
            }
        }
        // The last engine that is on cannot be switched off.
        .disabled(engines.isEnabled(engine) && engines.enabled().count == 1)
    }
}

// MARK: - App updates

/// Whether NovelDB looks for newer builds of itself, the button to look now, and what it found.
struct AppUpdatesForm: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        let updates = model.appUpdate
        Form {
            Section {
                Toggle("Check for app updates automatically", isOn: $model.settings.appUpdateCheck)
                Button {
                    Task { await model.checkAppUpdate(automatic: false) }
                } label: {
                    HStack {
                        Text(updates.checking ? "Checking..." : "Check for app updates now")
                        if updates.checking {
                            Spacer()
                            ProgressView()
                        }
                    }
                }
                .disabled(updates.checking || updates.phase == .downloading)
                if let offer = updates.offer {
                    Button {
                        updates.showingOffer = true
                    } label: {
                        Label(offer.title, systemImage: "arrow.down.circle")
                    }
                }
                if !updates.statusMessage.isEmpty {
                    Text(updates.statusMessage).font(.caption).foregroundStyle(.secondary)
                }
            } header: {
                Text("Updates")
            } footer: {
                Text("On by default; checked when the app starts and when you come back to it, at most once a day. Builds come from NovelDB's GitHub releases. Nothing is downloaded until you tap Update. iOS apps cannot install themselves: you send the checked file to SideStore, AltStore or a similar tool, or save it to Files.")
            }
            Section("In use") {
                LabeledContent("Version", value: updates.build.statusText)
            }
        }
        .themedBackground()
        .navigationTitle("App updates")
    }
}

// MARK: - npia

/// kpage login: the saved account, and Log in, which signs the app's browser in without showing it.
struct KpageLoginForm: View {
    @Environment(AppModel.self) private var model
    @State private var account = ""
    @State private var password = ""

    var body: some View {
        Form {
            Section {
                TextField("Account (email or phone number)", text: $account)
                    .textContentType(.username)
                    .keyboardType(.emailAddress)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                SecureField(model.kpageHasPassword ? "Password (saved)" : "Password", text: $password)
                    .textContentType(.password)
                Button(model.kpageWorking ? "Signing in..." : "Save and log in") {
                    model.saveKpageAccount(account, password: password)
                    password = ""
                    Task { await model.signInToKpage() }
                }
                .disabled(model.kpageWorking || account.trimmingCharacters(in: .whitespaces).isEmpty
                          || (password.isEmpty && !model.kpageHasPassword))
                Text(model.kpageStatus.isEmpty ? (model.kpageHasPassword ? "Account saved." : "No account saved yet.") : model.kpageStatus)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if model.kpageHasPassword || !account.isEmpty {
                    Button("Forget account", role: .destructive) {
                        model.forgetKpageAccount()
                        account = ""
                        password = ""
                    }
                    .disabled(model.kpageWorking)
                }
            } header: {
                Text("Account")
            } footer: {
                Text("Log in signs the app's browser in to kpage by itself, without showing the sign-in page; downloads use that sign-in. When kpage sends a verification code, a box asks for it; when it asks you to approve the sign-in on your phone, a message says so and the app waits. Stored only in the iOS Keychain.")
            }
        }
        .themedBackground()
        .navigationTitle("kpage login")
        .onAppear { account = model.kpageAccount }
    }
}

/// The kpage sign-in's questions, wherever the app is: the code kpage sent, or a note to approve it on the phone.
struct KpageSignInAlert: ViewModifier {
    @Environment(AppModel.self) private var model
    @State private var code = ""

    func body(content: Content) -> some View {
        let ask = model.kpageAsk
        content.alert(
            ask?.code == false ? "Approve the kpage sign-in" : "kpage verification code",
            isPresented: Binding(get: { model.kpageAsk != nil }, set: { shown in if !shown, model.kpageAsk != nil { model.answerKpage(nil) } }),
            presenting: ask
        ) { shown in
            if shown.code {
                TextField("Code", text: $code)
                    .keyboardType(.numberPad)
                Button("Send") {
                    let typed = code
                    code = ""
                    model.answerKpage(typed)
                }
                Button("Cancel", role: .cancel) {
                    code = ""
                    model.answerKpage(nil)
                }
            } else {
                Button("OK", role: .cancel) { model.answerKpage(nil) }
            }
        } message: { shown in
            Text((shown.code
                  ? "kpage sent a verification code to finish signing in. Enter it here."
                  : "Approve this sign-in on your phone. The app waits for up to 3 minutes.")
                 + (shown.text.isEmpty ? "" : "\n\n\(shown.text)"))
        }
    }
}

struct NpiaSettingsForm: View {
    @Environment(AppModel.self) private var model
    @State private var email = ""
    @State private var password = ""
    @State private var hasPassword = false
    @State private var hasLoginKey = false
    @State private var signingIn = false
    @State private var mappedCharacters = 0
    @State private var importingMapping = false
    @State private var mappingError: String?

    var body: some View {
        @Bindable var model = model
        Form {
            Section("Downloads") {
                Toggle("Download Author Notices", isOn: $model.settings.npia.includeNotices)
                Toggle("Browser fallback", isOn: $model.settings.npia.useBrowserFallback)
                Toggle("Auto-login on startup", isOn: $model.settings.npia.autoLogin)
            }
            Section {
                LabeledContent("Mapping", value: mappedCharacters > 0 ? "\(mappedCharacters) characters mapped" : "None")
                Button("Import mapping JSON") { importingMapping = true }
                if mappedCharacters > 0 {
                    Button("Clear", role: .destructive) {
                        FontMapping.clear()
                        reloadMapping()
                    }
                }
                if let mappingError {
                    Text(mappingError).font(.caption).foregroundStyle(.red)
                }
            } header: {
                Text("Font Mapping")
            } footer: {
                Text("The desktop font mapping file (a JSON object of character replacements). It is applied to npia chapter text and kept on this device only.")
            }
            .fileImporter(isPresented: $importingMapping, allowedContentTypes: [.json, .plainText, .data]) { result in
                importMapping(result)
            }
            Section {
                TextField("Email", text: $email)
                    .textContentType(.username)
                    .keyboardType(.emailAddress)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                SecureField(hasPassword ? "Password (saved)" : "Password", text: $password)
                    .textContentType(.password)
                Button(signingIn ? "Signing in..." : "Save and sign in") { saveAndSignIn() }
                    .disabled(signingIn || email.trimmingCharacters(in: .whitespaces).isEmpty || (password.isEmpty && !hasPassword))
                Text(hasLoginKey ? "Signed in (session key saved)" : "Not signed in")
                    .font(.caption)
                    .foregroundStyle(hasLoginKey ? Color.green : Color.secondary)
                if hasLoginKey {
                    Button("Forget saved session key", role: .destructive) {
                        model.secrets.set(nil, for: .npiaLoginKey)
                        reload()
                    }
                }
                if hasPassword || !email.isEmpty {
                    Button("Remove account", role: .destructive) {
                        model.secrets.set(nil, for: .npiaEmail)
                        model.secrets.set(nil, for: .npiaPassword)
                        model.secrets.set(nil, for: .npiaLoginKey)
                        reload()
                    }
                }
            } header: {
                Text("Account")
            } footer: {
                Text("Stored only in the iOS Keychain, never in settings files or exports. Downloads sign in with these when no session key is saved.")
            }
            Section {
                NavigationLink { TagSearchView() } label: {
                    HStack {
                        Label("Tag search", systemImage: "tag")
                        if model.tagSearch.isRunning {
                            Spacer()
                            ProgressView()
                        }
                    }
                }
            } footer: {
                Text("Find novel IDs by tags, scrape the whole catalog, or read the Top 100 lists. Save the IDs or send them to the link cart.")
            }
        }
        .themedBackground()
        .navigationTitle("npia login")
        .onAppear {
            reload()
            reloadMapping()
        }
    }

    private func saveAndSignIn() {
        model.secrets.set(email.trimmingCharacters(in: .whitespaces), for: .npiaEmail)
        if !password.isEmpty { model.secrets.set(password, for: .npiaPassword) }
        password = ""
        reload()
        signingIn = true
        Task { @MainActor in
            let signedIn = await model.signInToNpia()
            signingIn = false
            reload()
            model.message = signedIn ? "Signed in to npia" : "npia sign-in failed — check the email and password"
        }
    }

    private func reload() {
        email = model.secrets.string(for: .npiaEmail) ?? ""
        hasPassword = model.secrets.string(for: .npiaPassword) != nil
        hasLoginKey = model.secrets.string(for: .npiaLoginKey) != nil
    }

    private func reloadMapping() {
        mappedCharacters = FontMapping.load()?.count ?? 0
    }

    private func importMapping(_ result: Result<URL, Error>) {
        mappingError = nil
        do {
            let url = try result.get()
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            try FontMapping.importFile(url)
        } catch {
            mappingError = "Could not import: " + error.localizedDescription
        }
        reloadMapping()
    }
}

// MARK: - Images

struct ImageSettingsForm: View {
    @Environment(AppModel.self) private var model
    @FocusState private var editingHeight: Bool
    @State private var heightText = ""
    let stitchingOnly: Bool

    init(stitchingOnly: Bool = false) {
        self.stitchingOnly = stitchingOnly
    }

    var body: some View {
        @Bindable var model = model
        Form {
            if !stitchingOnly {
                Section("Chapter images") {
                    Toggle("Skip chapter images (keep cover)", isOn: Binding(
                        get: { model.settings.images.skipChapterImages ?? false },
                        set: { model.settings.images.skipChapterImages = $0 }))
                    Picker("Skip images for", selection: Binding(
                        get: { model.settings.images.skipImagesAllSites ?? false },
                        set: { model.settings.images.skipImagesAllSites = $0 })) {
                        Text("BKR only").tag(false)
                        Text("All sites").tag(true)
                    }.pickerStyle(.inline).disabled(model.settings.images.skipChapterImages != true)
                    Toggle("Save Image URLs Only", isOn: $model.settings.images.saveImageURLsOnly)
                    Toggle("Compress chapter images", isOn: $model.settings.images.compress)
                    Group {
                        Picker("Format", selection: $model.settings.images.format) {
                            ForEach(ImageFormat.allCases, id: \.self) { Text($0.label).tag($0) }
                        }
                        Stepper("Quality: \(model.settings.images.quality)", value: $model.settings.images.quality, in: 10...100, step: 5)
                        Picker("Max width", selection: Binding(
                            get: { model.settings.images.maxImageWidth },
                            set: { model.settings.images.maxWidth = $0 }
                        )) {
                            ForEach(ImageSettings.widths, id: \.self) { width in
                                Text(width == 0 ? "Original" : "\(width) px").tag(width)
                            }
                        }
                        Toggle("Convert GIFs", isOn: $model.settings.images.convertGIFs)
                        Toggle("Static images only", isOn: $model.settings.images.staticOnly)
                        Stepper("Image Compression Workers: \(model.settings.images.compressionWorkers)", value: $model.settings.images.compressionWorkers, in: 1...8)
                    }
                    .disabled(!model.settings.images.compress || model.settings.images.saveImageURLsOnly)
                    Text("Max width scales wider chapter images down when they are compressed; the proportions are kept and smaller images are not enlarged.")
                        .font(.footnote).foregroundStyle(.secondary)
                    Text("Includes CBZ, Folder and ZIP exports.").font(.footnote).foregroundStyle(.secondary)
                }
                Section("Cover") {
                    Toggle("Compress Cover", isOn: $model.settings.images.compressCover)
                    Group {
                        Picker("Cover format", selection: $model.settings.images.coverFormat) {
                            ForEach(ImageFormat.allCases, id: \.self) { Text($0.label).tag($0) }
                        }
                        Stepper("Cover quality: \(model.settings.images.coverQuality)", value: $model.settings.images.coverQuality, in: 10...100, step: 5)
                    }
                    .disabled(!model.settings.images.compressCover)
                }
                Section {
                    OptionalNumberField(title: "Shrink EPUB/PDF to target size (MB)", value: $model.settings.images.recompressTargetMB, defaultValue: 20)
                } header: {
                    Text("Book")
                } footer: {
                    Text("The size target re-encodes JPEG and WebP images at lower quality, up to four passes.")
                }
            }
            Section("Stitching") {
                Toggle("Stitch Webtoon images", isOn: Binding(
                    get: { model.settings.images.stitchingEnabled },
                    set: { model.settings.images.stitchImages = $0 }
                ))
                let height = model.settings.images.stitchMaxHeight
                let unlimited = 32_001.0
                Text("Max strip height")
                HStack {
                    Slider(value: Binding(
                        get: { height == 0 ? unlimited : Double(height) },
                        set: {
                            editingHeight = false
                            model.settings.images.stitchHeight = $0 == unlimited ? 0 : Int($0)
                        }
                    ), in: 1...unlimited) { Text("Max strip height") }
                    .accessibilityValue(Text(height == 0 ? "Unlimited" : "\(height) pixels"))
                    Text("∞").accessibilityHidden(true)
                    TextField("Height (px)", text: $heightText, prompt: Text("Unlimited"))
                        .keyboardType(.numberPad)
                        .multilineTextAlignment(.trailing)
                        .frame(width: 88)
                        .accessibilityLabel("Max strip height in pixels")
                        .focused($editingHeight)
                        .onChange(of: height, initial: true) {
                            if !editingHeight { heightText = height == 0 ? "" : String(height) }
                        }
                        .onChange(of: editingHeight) {
                            if !editingHeight { heightText = height == 0 ? "" : String(height) }
                        }
                        .onChange(of: heightText) {
                            if editingHeight, let value = Int(heightText), (0...32_000).contains(value) {
                                model.settings.images.stitchHeight = value
                            }
                        }
                }
                .disabled(!model.settings.images.stitchingEnabled)
                Toggle("Always create chapter subfolders", isOn: Binding(
                    get: { model.settings.images.chapterFoldersEnabled },
                    set: { model.settings.images.stitchChapterFolders = $0 }
                ))
                .disabled(!model.settings.images.stitchingEnabled)
                Text("Chapters with multiple stitched strips always get a subfolder.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            .disabled(model.settings.images.saveImageURLsOnly)
        }
        .themedBackground()
        .navigationTitle(stitchingOnly ? "Stitching" : "Images")
    }
}

// MARK: - Text and PDF

struct TextSettingsForm: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        Form {
            Section("Text") {
                Toggle("Remove Leading Spaces", isOn: $model.settings.text.stripLeadingSpaces)
                Toggle("Remove Newlines / <br>", isOn: $model.settings.text.removeNewlines)
                Toggle("Blank line after each paragraph", isOn: $model.settings.text.blankParagraphLines)
                Toggle("Save as HTML (instead of TXT)", isOn: $model.settings.text.saveHTML)
            }
            Section("PDF") {
                Toggle("Table of Contents", isOn: $model.settings.text.pdfTOC)
                Toggle("TOC Page Numbers", isOn: $model.settings.text.pdfCounterLayout)
                    .disabled(!model.settings.text.pdfTOC)
                Toggle("Page Numbers", isOn: $model.settings.text.pdfPageNumbers)
            }
        }
        .themedBackground()
        .navigationTitle("Text and PDF")
    }
}

// MARK: - Catalog site

struct CatalogSiteForm: View {
    @AppStorage(CatalogSite.storageKey) private var site = CatalogSite.genericAddress
    @AppStorage(CatalogSite.cartLinksKey) private var cartLinks = true
    @State private var address = ""

    var body: some View {
        Form {
            Section {
                TextField("Catalog site", text: $address)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                    .submitLabel(.done)
                    .onSubmit(save)
                if !address.trimmingCharacters(in: .whitespaces).isEmpty && candidate == nil {
                    Text("Enter a full site address, like https://example.com")
                        .font(.caption).foregroundStyle(.red)
                }
                Button("Save", action: save)
                    .disabled(candidate == nil || candidate?.absoluteString == site)
                Button("Use Generic search") {
                    site = CatalogSite.genericAddress
                    address = site
                }
                .disabled(site == CatalogSite.genericAddress)
                Button("Use NovelDB") {
                    site = CatalogSite.defaultAddress
                    address = site
                }
                .disabled(site == CatalogSite.defaultAddress)
                Button("Use NovelDB Next") {
                    site = CatalogSite.nextAddress
                    address = site
                }
                .disabled(site == CatalogSite.nextAddress)
            } footer: {
                Text("Generic search (the default) searches 1,000+ sites by title, tag or novel ID, shows the top lists, and reads or downloads a book from its details. On NovelDB, cards open their details, \"Open novel\" opens the Browser tab, and the link-cart button (bottom left of the cover) adds the book to the Add tab. NovelDB Next cards have a link-cart button too, at the bottom right of the cover. On the sites NovelDB downloads from, links to other sites open in the Browser tab, and a page it can download gets a floating \"Download\" button (bottom right) that adds the page to the cart.")
            }
            Section {
                Toggle("Send outside links to the link cart", isOn: $cartLinks)
            } footer: {
                Text("Applies only to sites other than NovelDB, NovelDB Next and the sites NovelDB downloads from. There, links to other sites read \"Download\" and add the link to the cart. Off: they open in the Browser tab.")
            }
        }
        .themedBackground()
        .navigationTitle("Catalog site")
        .onAppear { address = site }
    }

    /// "example.com" becomes "https://example.com"; incomplete addresses such as "https://" give nil.
    private var candidate: URL? {
        var text = address.trimmingCharacters(in: .whitespaces)
        if !text.contains("://") { text = "https://" + text }
        return CatalogSite.valid(text)
    }

    private func save() {
        var text = address.trimmingCharacters(in: .whitespaces)
        if !text.contains("://") { text = "https://" + text }
        guard let url = CatalogSite.valid(text) else { return }
        site = url.absoluteString
        address = site
    }
}

// MARK: - Browser

struct BrowserSettingsForm: View {
    @AppStorage(BrowserTranslate.storageKey) private var languageCode = BrowserTranslate.defaultLanguage

    var body: some View {
        Form {
            Section {
                FlowLayout(spacing: 8) {
                    ForEach(BrowserTranslate.languages) { language in
                        ChipToggle(title: language.name, isOn: Binding(
                            get: { BrowserTranslate.language(languageCode).code == language.code },
                            set: { if $0 { languageCode = language.code } }
                        ))
                    }
                }
            } header: {
                Text("Translate pages into")
            } footer: {
                Text("The Translate button in the Browser tab (文A) shows the page in this language using Google Translate, on the real site, so your sign-ins and the download buttons keep working. A site that blocks the translator can be opened as a translated copy instead; sign-ins do not apply on the copy.")
            }
        }
        .themedBackground()
        .navigationTitle("Browser")
    }
}

// MARK: - Appearance

struct AppearanceSettingsForm: View {
    @AppStorage(ThemeMode.storageKey) private var theme = ThemeMode.system.rawValue
    @AppStorage(Accent.storageKey) private var accent = Accent.halgakosRose.rawValue

    var body: some View {
        Form {
            Section {
                FlowLayout(spacing: 8) {
                    ForEach(ThemeMode.allCases) { mode in
                        ChipToggle(title: mode.label, isOn: Binding(get: { theme == mode.rawValue }, set: { if $0 { theme = mode.rawValue } }))
                    }
                }
            } header: {
                Text("Theme")
            } footer: {
                Text("AMOLED is the dark theme with pure-black backgrounds.")
            }
            Section {
                ForEach(Accent.allCases) { option in
                    Button {
                        accent = option.rawValue
                    } label: {
                        HStack(spacing: 10) {
                            Circle().fill(option.seed).frame(width: 16, height: 16)
                            Text(option.label).foregroundStyle(Color.primary)
                            Spacer()
                            if accent == option.rawValue {
                                Image(systemName: "checkmark").foregroundStyle(Color.accentColor)
                            }
                        }
                    }
                }
            } header: {
                Text("Accent")
            } footer: {
                Text("Halgakos Rose is the Glossarion theme.")
            }
        }
        .themedBackground()
        .navigationTitle("Appearance")
    }
}

// MARK: - Screen and background

struct BackgroundSettingsForm: View {
    @AppStorage(BackgroundActivity.keepAwakeKey) private var keepAwake = true
    @AppStorage(BackgroundActivity.continuedProcessingKey) private var continueInBackground = true
    @Environment(AppModel.self) private var model

    var body: some View {
        Form {
            Section {
                Toggle("Keep screen awake while downloading", isOn: $keepAwake)
            } footer: {
                Text("iOS pauses apps soon after the screen locks; keeping it awake is the most reliable way to finish long downloads.")
            }
            Section {
                Toggle("Continue in background", isOn: $continueInBackground)
                    .disabled(!BackgroundActivity.supportsContinuedProcessing)
            } footer: {
                if BackgroundActivity.supportsContinuedProcessing {
                    Text("Downloads keep running with a system progress indicator after you leave the app. iOS may still stop them under heavy load.")
                } else {
                    Text("Needs iOS 26. On earlier versions downloads get a short grace period after you leave the app.")
                }
            }
        }
        .themedBackground()
        .navigationTitle("Screen and background")
        .onChange(of: keepAwake) { model.background.settingsChanged() }
    }
}
