package com.shirochi.npia.app.ui

import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.shirochi.npia.app.AppUpdateState
import com.shirochi.npia.app.AppViewModel
import com.shirochi.npia.app.BrowserTranslate
import com.shirochi.npia.app.BuildConfig
import com.shirochi.npia.app.FileActions
import com.shirochi.npia.app.DEFAULT_CATALOG_URL
import com.shirochi.npia.app.GENERIC_CATALOG_URL
import com.shirochi.npia.app.NOVELDB_NEXT_URL
import com.shirochi.npia.app.validCatalogUrl
import com.shirochi.npia.app.Route
import com.shirochi.npia.app.model.count
import com.shirochi.npia.core.AppSettings
import com.shirochi.npia.core.ChineseScript
import com.shirochi.npia.core.EngineSettings
import com.shirochi.npia.core.ImageFormat
import com.shirochi.npia.core.NamingMode
import com.shirochi.npia.core.SecretKey
import com.shirochi.npia.core.SharedOverrides
import com.shirochi.npia.core.SiteEngine
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.sources.engines.RuleEngine
import com.shirochi.npia.sources.engines.RuleEngines
import com.shirochi.npia.sources.npia.NpiaFontMapping
import com.shirochi.npia.sources.reader.CustomEngines
import com.shirochi.npia.upload.Uploader
import com.shirochi.npia.core.UploadSettings
import com.shirochi.npia.upload.UploaderCatalog

@Composable
internal fun SettingsColumn(content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 24.dp), content = content)
}

/** Current settings plus a setter, for the forms below. */
@Composable
private fun settingsState(model: AppViewModel): Pair<AppSettings, ((AppSettings) -> AppSettings) -> Unit> {
    val settings by model.manager.settings.collectAsStateWithLifecycle()
    return settings to model.manager::updateSettings
}

@Composable
fun SettingsScreen(model: AppViewModel) {
    val update by model.manager.appUpdater.state.collectAsStateWithLifecycle()
    SettingsColumn {
        SectionHeader("Downloads")
        NavRow("General", "Format, chapter range, threads, rate limiting, cache") { model.push(Route.General) }
        NavRow("Per-source overrides") { model.push(Route.Overrides) }
        NavRow("Source options", "kpage, ntk, nweb, kobo, twkan") { model.push(Route.SourceOptions) }
        NavRow("Site engines", "Engine order, fallbacks and updates") { model.push(Route.Engines) }
        NavRow("npia login", "Account, notices, tag search") { model.push(Route.Npia) }
        NavRow("kpage login", "Account; signs the browser in without showing it") { model.push(Route.Kpage) }
        NavRow("Enter App", "Sign in to sfc, qdn and rbooks") { model.push(Route.EnterApp) }
        NavRow("Signed-in sites", "Logins saved by the Browser tab") { model.push(Route.Sites) }
        SectionHeader("Output")
        NavRow("Images", "Compression, cover, size target") { model.push(Route.Images) }
        NavRow("Text and PDF") { model.push(Route.Text) }
        SectionHeader("Sharing")
        NavRow("Upload", "Hosts and automatic upload") { model.push(Route.Upload) }
        SectionHeader("App")
        NavRow("Advanced", "Debug and chapter timing") { model.push(Route.Advanced) }
        NavRow("App updates", (update as? AppUpdateState.Available)?.let { "Update available: ${it.offer.version}" } ?: model.manager.appUpdater.build.statusLine) {
            model.push(Route.AppUpdates)
        }
        NavRow("Appearance", "Theme and accent colour") { model.push(Route.Appearance) }
        NavRow("Catalog site", "The website shown in the Catalog tab") { model.push(Route.CatalogSite) }
        NavRow("Browser", "Language the Browser tab translates pages into") { model.push(Route.BrowserSettings) }
        NavRow("Screen and background", "Battery optimization and the background test") { model.push(Route.Background) }
        NavRow("Import / export", "Desktop config.json and app settings") { model.push(Route.Transfer) }
    }
}

// General

@Composable
fun GeneralSettingsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    val shared = settings.shared
    fun set(change: (com.shirochi.npia.core.SharedSettings) -> com.shirochi.npia.core.SharedSettings) = update { it.copy(shared = change(it.shared)) }
    model.manager.preferencesFlow.collectAsStateWithLifecycle().value
    SettingsColumn {
        SectionHeader("Output")
        FormatPicker(shared.formats) { f -> set { it.copy(formats = f) } }
        ChoiceRow("File Naming", shared.namingMode, NamingMode.entries, { if (it == NamingMode.TITLE) "Save as Title" else "Save as ID" }, { m -> set { it.copy(namingMode = m) } })
        SwitchRow("Separate TXT files", shared.separateTxt, { v -> set { it.copy(separateTxt = v) } })
        SwitchRow("Number chapters", shared.numberChapters, { v -> set { it.copy(numberChapters = v) } })

        SectionHeader("Chapter Range")
        RangeRow("Chapter range", shared.rangeFrom, shared.rangeTo, shared.rangeList, "all, 4-7, 4,7") { typed ->
            set { it.copy(rangeFrom = typed.from, rangeTo = typed.to, rangeList = typed.list) }
        }
        Footnote("One chapter (4), a range (4-7) or a list (4,7). A download of a range is named after it, such as \"Title (4-7)\", so it never replaces the whole book.")
        SwitchRow("Auto purchase", shared.autoPurchase, { v -> set { it.copy(autoPurchase = v) } })
        if (shared.autoPurchase) {
            RangeRow("Chapters to purchase", shared.purchaseFrom, shared.purchaseTo, shared.purchaseList, "4, 4-7, 4,7") { typed ->
                set { it.copy(purchaseFrom = typed.from, purchaseTo = typed.to, purchaseList = typed.list) }
            }
        }
        Footnote("Unlocks the locked chapters in its range with the account's free tickets before downloading them: a gift ticket first, then wait-for-free, then tickets you already hold. It never pays. kpage only for now.")
        SwitchRow("Skip paid", shared.skipPaid, { v -> set { it.copy(skipPaid = v) } })
        SwitchRow("Generate on stop", shared.generateOnStop, { v -> set { it.copy(generateOnStop = v) } })

        SectionHeader("Threads and Rate Limiting")
        StepperRow("Threads", shared.threads, 1..16, { v -> set { it.copy(threads = v) } })
        StepperRow("Image Workers", shared.imageWorkers, 1..16, { v -> set { it.copy(imageWorkers = v) } })
        DecimalField("Rate Limiting Min (s)", shared.intervalMin, { v -> set { it.copy(intervalMin = v) } })
        DecimalField("Rate Limiting Max (s)", shared.intervalMax, { v -> set { it.copy(intervalMax = v) } })
        StepperRow("Retries", shared.maxRetries, 0..30, { v -> set { it.copy(maxRetries = v) } })
        StepperRow("Downloads at once", model.manager.preferences.maxConcurrentJobs, 1..3, { model.manager.setMaxConcurrentJobs(it) })

        SectionHeader("Network")
        StepperRow("Request timeout (s)", shared.requestTimeoutSeconds, 10..600, { v -> set { it.copy(requestTimeoutSeconds = v) } }, step = 10)
        StepperRow("Page load wait (s)", shared.pageLoadTimeoutSeconds, 10..600, { v -> set { it.copy(pageLoadTimeoutSeconds = v) } }, step = 10)
        Footnote("Minimum wait for a server or a page. Sources that need longer keep their own.")

        SectionHeader("Cache")
        SwitchRow("Use Cache", shared.useCache, { v -> set { it.copy(useCache = v) } })
        SwitchRow("Cache Images", shared.cacheImages, { v -> set { it.copy(cacheImages = v) } })

    }
}

@Composable
fun AdvancedSettingsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    SettingsColumn {
        SectionHeader("Debug")
        SwitchRow("Chapter timing", settings.shared.chapterTiming, { value ->
            update { it.copy(shared = it.shared.copy(chapterTiming = value)) }
        })
        Footnote("Adds the scrape duration to each chapter log. The final log includes the total download, file generation, and upload time.")
    }
}

// Per-source overrides

@Composable
fun OverridesListScreen(model: AppViewModel) {
    val (settings, _) = settingsState(model)
    SettingsColumn {
        SourceId.entries.forEach { source ->
            val count = settings.overrides[source.raw]?.count ?: 0
            NavRow(source.raw, if (count > 0) "$count changed" else null) { model.push(Route.OverrideForm(source)) }
        }
    }
}

@Composable
fun OverrideFormScreen(model: AppViewModel, source: SourceId) {
    val (settings, update) = settingsState(model)
    val shared = settings.shared
    val overrides = settings.overrides[source.raw] ?: SharedOverrides()
    fun set(change: (SharedOverrides) -> SharedOverrides) = update { current ->
        val next = change(current.overrides[source.raw] ?: SharedOverrides())
        current.copy(overrides = current.overrides.toMutableMap().apply { if (next.isEmpty) remove(source.raw) else put(source.raw, next) })
    }
    val onOff = { v: Boolean -> if (v) "on" else "off" }
    SettingsColumn {
        OverrideRow("Formats", overrides.formats, shared.formats, { f -> f.joinToString { it.raw.uppercase() } }, { v -> set { it.copy(formats = v) } }) { value, change ->
            FormatPicker(value, change)
        }
        OverrideRow("Threads", overrides.threads, shared.threads, { "$it" }, { v -> set { it.copy(threads = v) } }) { value, change ->
            StepperRow("Threads", value, 1..16, change)
        }
        OverrideRow("Rate Limiting Min", overrides.intervalMin, shared.intervalMin, { "${formatNumber(it)} s" }, { v -> set { it.copy(intervalMin = v) } }) { value, change ->
            DecimalField("Seconds", value, change)
        }
        OverrideRow("Rate Limiting Max", overrides.intervalMax, shared.intervalMax, { "${formatNumber(it)} s" }, { v -> set { it.copy(intervalMax = v) } }) { value, change ->
            DecimalField("Seconds", value, change)
        }
        OverrideRow("From", overrides.rangeFrom, shared.rangeFrom ?: 1, { "$it" }, { v -> set { it.copy(rangeFrom = v) } }) { value, change ->
            IntField("Chapter", value, change)
        }
        OverrideRow("To", overrides.rangeTo, shared.rangeTo ?: 1, { "$it" }, { v -> set { it.copy(rangeTo = v) } }) { value, change ->
            IntField("Chapter", value, change)
        }
        OverrideRow("Use Cache", overrides.useCache, shared.useCache, onOff, { v -> set { it.copy(useCache = v) } }) { value, change ->
            SwitchRow("Enabled", value, change)
        }
        OverrideRow("Cache Images", overrides.cacheImages, shared.cacheImages, onOff, { v -> set { it.copy(cacheImages = v) } }) { value, change ->
            SwitchRow("Enabled", value, change)
        }
        OverrideRow("Number chapters", overrides.numberChapters, shared.numberChapters, onOff, { v -> set { it.copy(numberChapters = v) } }) { value, change ->
            SwitchRow("Enabled", value, change)
        }
        OverrideRow("Separate TXT files", overrides.separateTxt, shared.separateTxt, onOff, { v -> set { it.copy(separateTxt = v) } }) { value, change ->
            SwitchRow("Enabled", value, change)
        }
        Footnote("Switched-off rows follow General settings.")
        if (settings.overrides[source.raw] != null) {
            TextButton(onClick = { set { SharedOverrides() } }, modifier = Modifier.padding(start = 8.dp)) {
                Text("Reset ${source.raw} to shared", color = MaterialTheme.colorScheme.error)
            }
        }
    }
}

// Source options

@Composable
fun SourceOptionsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    SettingsColumn {
        for (source in listOf(SourceId.KPAGE, SourceId.NTK, SourceId.NWEB, SourceId.KOBO)) {
            SourceOptions(source, settings) { next -> update { it.copy(sources = next.sources, images = next.images, npia = next.npia) } }
        }
        // twkan.com is a generic site (no source of its own); it serves Traditional Chinese.
        Text(
            "twkan options",
            style = MaterialTheme.typography.titleSmall,
            color = MaterialTheme.colorScheme.primary,
            modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 10.dp, bottom = 2.dp),
        )
        val script = settings.sources.twkanScript
        ChipFlow {
            for ((value, label) in listOf(ChineseScript.TRADITIONAL to "Traditional (繁體)", ChineseScript.SIMPLIFIED to "Simplified (简体)")) {
                ToggleChip(label, script == value) { on ->
                    if (on) update { it.copy(sources = it.sources.copy(twkanScript = value)) }
                }
            }
        }
    }
}

// Site engines

private const val NOVEL_DOWNLOADER_URL = "https://github.com/404-novel-project/novel-downloader"
private const val WEBTOEPUB_URL = "https://github.com/dteviot/WebToEpub"

/** The engines' makers, licences and repositories, one per line in the credits. */
private val ENGINE_CREDITS = listOf(
    Triple("novel-downloader", "the 404 Novel Project (AGPL-3.0)", NOVEL_DOWNLOADER_URL),
    Triple("WebToEpub", "David Teviotdale and contributors (GPL-3.0)", WEBTOEPUB_URL),
    Triple("LNReader plugins", "the LNReader team (MIT)", "https://github.com/LNReader/lnreader-plugins"),
    Triple("HaruNeko", "the HaruNeko team (Unlicense)", "https://github.com/manga-download/haruneko"),
    Triple("lightnovel-crawler", "Sudipto Chandra and contributors (GPL-3.0)", "https://github.com/lncrawl/lightnovel-crawler"),
    Triple("FanFicFare", "Jim Miller and contributors (Apache-2.0)", "https://github.com/JimmXinu/FanFicFare"),
    Triple("gallery-dl", "Mike Fährmann and contributors (GPL-2.0)", "https://github.com/mikf/gallery-dl"),
    Triple("Pyodide", "the Pyodide contributors (MPL-2.0)", "https://github.com/pyodide/pyodide"),
)

private fun engineHint(engine: SiteEngine): String = when (engine) {
    SiteEngine.NATIVE -> "The app's own scrapers for the sites it knows best."
    SiteEngine.NOVEL_DOWNLOADER -> "novel-downloader's rules, mostly Chinese and Japanese sites."
    SiteEngine.WEBTOEPUB -> "WebToEpub's parsers for 650+ sites, mostly English translations."
    SiteEngine.LNREADER -> "LNReader's plugins for 320+ novel sites in many languages."
    SiteEngine.HARUNEKO -> "HaruNeko's websites: 800+ manga, manhwa and comic sites."
    SiteEngine.LNCRAWL -> "lightnovel-crawler's sources: 400+ novel sites (Python, in the app)."
    SiteEngine.FANFICFARE -> "FanFicFare's adapters: 100+ fan-fiction archives and forums (Python, in the app)."
    SiteEngine.GALLERYDL -> "gallery-dl's extractors: manga sites such as fanfox and mangahere (Python, in the app)."
    SiteEngine.MANGAPEAK -> "Article Image Queue's MangaPeak reader (Python, in the app)."
    SiteEngine.TAKO -> "Tako's MangaDex and MangaHere readers (Python, in the app)."
    SiteEngine.CUSTOM -> "Your own engines: Python files and userscripts added below (the desktop's formats)."
    SiteEngine.GENERIC -> "Any other site: reads the chapter list and text without site rules."
}

@Composable
fun EngineSettingsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    val engines = settings.engines
    val status by model.manager.engineUpdates.collectAsStateWithLifecycle()
    // Read again when a check finishes, since it may have installed a newer bundle.
    val bundles = remember(status.changes) { RuleEngine.ALL.map { it to RuleEngines.store.current(it) } }
    fun set(change: (EngineSettings) -> EngineSettings) = update { it.copy(engines = change(it.engines)) }
    val order = engines.fullOrder()
    val onlyOne = engines.enabled().size == 1
    SettingsColumn {
        Footnote("Each link tries these in order until one finds chapters. Move engines up or down, and untick an engine to skip it. At least one stays on.")
        order.forEachIndexed { index, engine ->
            val on = engines.isEnabled(engine)
            Row(Modifier.fillMaxWidth().padding(start = 8.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Checkbox(checked = on, onCheckedChange = { v -> set { it.withEnabled(engine, v) } }, enabled = !(on && onlyOne))
                Column(Modifier.weight(1f)) {
                    Text("${index + 1}. ${engine.label}")
                    Text(engineHint(engine), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                TextButton(onClick = { set { it.moved(engine, -1) } }, enabled = index > 0) { Text("\u2191") }
                TextButton(onClick = { set { it.moved(engine, 1) } }, enabled = index < order.lastIndex) { Text("\u2193") }
            }
        }
        TextButton(
            onClick = { set { it.resetOrder() } },
            enabled = !engines.isDefaultOrder || engines.enabled().size != order.size,
            modifier = Modifier.padding(start = 8.dp),
        ) { Text("Default order") }
        SwitchRow(
            "Dynamic priority",
            engines.dynamicPriority,
            { v -> set { it.copy(dynamicPriority = v) } },
            subtitle = "A link no built-in scraper owns goes only to the engines that list its site, then the generic fallback. Off: it tries every engine that is on, in order.",
        )
        Footnote("A built-in scraper hands over to the other engines only on sites they list.")
        CustomEnginesSection(model) { set { it.withEnabled(SiteEngine.TAKO, true) } }

        SectionHeader("Updates")
        bundles.forEach { (engine, bundle) ->
            Footnote(if (bundle != null) "${engine.title}: ${bundle.label}." else "${engine.title}: missing from this build.")
        }
        RuleEngine.ALL.forEach { rule ->
            SwitchRow(
                "Update the ${rule.title} automatically",
                engines.autoUpdate(rule.engine),
                { v -> set { it.withAutoUpdate(rule.engine, v) } },
            )
        }
        Footnote(
            "All are on by default and checked once a day. Updates come from NovelDB's GitHub releases, where a daily job rebuilds " +
                "each engine from its official repository and checks that it loads before publishing it. A downloaded update that fails to load is set aside.",
        )
        TextButton(
            onClick = { model.manager.checkEngineUpdates() },
            enabled = !status.checking,
            modifier = Modifier.padding(start = 8.dp),
        ) { Text(if (status.checking) "Checking…" else "Check for updates now") }
        status.results.forEach { Footnote(it.message) }

        val link = SpanStyle(color = MaterialTheme.colorScheme.primary, textDecoration = TextDecoration.Underline)
        Text(
            buildAnnotatedString {
                // One engine per line: its name, its makers and licence, and its repository.
                ENGINE_CREDITS.forEachIndexed { index, (name, by, url) ->
                    if (index > 0) append("\n")
                    append("$name by $by: ")
                    withLink(LinkAnnotation.Url(url, TextLinkStyles(link))) { append(url) }
                }
            },
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
        )
    }
}

// App updates

@Composable
fun AppUpdatesScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    val manager = model.manager
    val updater = manager.appUpdater
    val state by updater.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val build = updater.build
    val busy = state is AppUpdateState.Checking || state is AppUpdateState.Downloading || state is AppUpdateState.Installing
    SettingsColumn {
        SectionHeader("This app")
        Column(Modifier.padding(horizontal = 16.dp, vertical = 4.dp)) {
            Text("Version in use", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(build.statusLine)
        }

        SectionHeader("Updates")
        SwitchRow(
            "Check for app updates automatically",
            settings.appUpdateCheck,
            { v -> update { it.copy(appUpdateCheck = v) } },
            subtitle = "Once a day, when NovelDB starts or comes back to the foreground. Nothing is downloaded or installed until you tap Update.",
        )
        TextButton(
            onClick = { updater.checkNow() },
            enabled = !busy && !build.isDevelopment,
            modifier = Modifier.padding(start = 8.dp),
        ) { Text(if (state is AppUpdateState.Checking) "Checking…" else "Check for app updates now") }
        if (build.isDevelopment) {
            Footnote("Only builds made by the release workflow can update themselves. This one was made locally or for testing.")
        }
        when (val s = state) {
            AppUpdateState.Idle, AppUpdateState.Checking -> Unit
            is AppUpdateState.Message -> Footnote(s.text)
            is AppUpdateState.Available -> {
                Footnote("${s.offer.title} (${formatMegabytes(s.offer.asset.size)}).")
                Row(Modifier.padding(start = 8.dp)) {
                    TextButton(onClick = { updater.startUpdate() }) { Text("Update") }
                    TextButton(onClick = { FileActions.openUrl(context, s.offer.releaseUrl) }) { Text("Release notes") }
                }
            }
            is AppUpdateState.NeedsPermission -> {
                Footnote("${s.offer.title}. Android needs your permission before NovelDB can install it.")
                Row(Modifier.padding(start = 8.dp)) {
                    TextButton(onClick = { updater.openInstallSettings(context) }) { Text("Open settings") }
                    TextButton(onClick = { updater.dismissNotice() }) { Text("Cancel") }
                }
            }
            is AppUpdateState.Downloading -> {
                Footnote("Downloading ${s.offer.version}: ${formatMegabytes(s.received)} of ${formatMegabytes(s.total)}")
                LinearProgressIndicator(
                    progress = { if (s.total > 0) (s.received.toFloat() / s.total).coerceIn(0f, 1f) else 0f },
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
                )
                TextButton(onClick = { updater.cancel() }, modifier = Modifier.padding(start = 8.dp)) { Text("Cancel") }
            }
            is AppUpdateState.Installing -> {
                Footnote("Waiting for Android to install ${s.offer.version}. NovelDB closes when it is installed; open it again afterwards.")
                TextButton(onClick = { updater.reopenInstaller() }, modifier = Modifier.padding(start = 8.dp)) { Text("Open installer again") }
            }
            is AppUpdateState.Failed -> {
                Footnote(s.text)
                TextButton(onClick = { updater.startUpdate() }, modifier = Modifier.padding(start = 8.dp)) { Text("Try again") }
            }
        }
        Footnote(
            "Updates come from NovelDB's GitHub releases. The downloaded file must match the size and SHA-256 in the release's manifest, " +
                "and Android installs it only if it is signed with the same key as this app.",
        )

        if (BuildConfig.DEBUG) {
            SectionHeader("Debug build")
            var address by remember { mutableStateOf(manager.preferences.updateBaseOverride) }
            OutlinedTextField(
                value = address,
                onValueChange = { address = it },
                label = { Text("Update server (releases address)") },
                placeholder = { Text("http://10.0.2.2:8000") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { manager.preferences.updateBaseOverride = address }),
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
            )
            Row(Modifier.padding(horizontal = 8.dp)) {
                TextButton(onClick = { manager.preferences.updateBaseOverride = address }) { Text("Save") }
                TextButton(onClick = {
                    address = ""
                    manager.preferences.updateBaseOverride = ""
                }) { Text("Use GitHub") }
            }
            Footnote(
                "Only in debug builds. The manifest is read from <address>/latest/download/update-android.json and the file from " +
                    "<address>/download/<tag>/<name>. Plain http works for 10.0.2.2, localhost and 127.0.0.1.",
            )
        }
    }
}

// npia

/** kpage login: the saved account, and Log in, which signs the app's browser in without showing it. */
@Composable
fun KpageLoginScreen(model: AppViewModel) {
    val manager = model.manager
    val version by manager.sessionVersion.collectAsStateWithLifecycle()
    val working by manager.kpageWorking.collectAsStateWithLifecycle()
    val status by manager.kpageStatus.collectAsStateWithLifecycle()
    var account by remember(version) { mutableStateOf(manager.kpageAccount()) }
    var password by remember { mutableStateOf("") }
    val hasPassword = remember(version) { manager.kpageHasPassword() }

    SettingsColumn {
        Footnote(
            "Save your kpage account, then Log in signs the app's browser in by itself, without showing the " +
                "sign-in page. Downloads use that sign-in. When kpage sends a verification code, a box asks for " +
                "it; when it asks you to approve the sign-in on your phone, a message says so and the app waits. " +
                "The password is kept in the app's encrypted storage."
        )
        SectionHeader("Account")
        OutlinedTextField(
            value = account, onValueChange = { account = it }, label = { Text("Account (email or phone number)") }, singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
        )
        OutlinedTextField(
            value = password, onValueChange = { password = it }, label = { Text(if (hasPassword) "Password (saved)" else "Password") },
            singleLine = true, visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
        )
        Footnote(status.ifEmpty { if (hasPassword) "Account saved." else "No account saved yet." })
        Row(Modifier.padding(start = 8.dp)) {
            TextButton(enabled = !working && account.isNotBlank() && (hasPassword || password.isNotEmpty()), onClick = {
                manager.saveKpageAccount(account, password)
                password = ""
                manager.signInToKpage()
            }) { Text(if (working) "Signing in…" else "Save and log in") }
            if (hasPassword || account.isNotBlank()) {
                TextButton(enabled = !working, onClick = { manager.forgetKpageAccount(); password = "" }) {
                    Text("Forget", color = MaterialTheme.colorScheme.error)
                }
            }
        }
    }
}

/** The kpage sign-in's questions, wherever the app is: the code kpage sent, or a note to approve it on the phone. */
@Composable
fun KpageSignInDialog(model: AppViewModel) {
    val manager = model.manager
    val ask by manager.kpageAsk.collectAsStateWithLifecycle()
    val shown = ask ?: return
    var code by remember(shown) { mutableStateOf("") }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = { manager.answerKpage(shown, null) },
        title = { Text(if (shown.code) "kpage verification code" else "Approve the kpage sign-in") },
        text = {
            Column {
                Text(
                    if (shown.code) "kpage sent a verification code to finish signing in. Enter it here."
                    else "Approve this sign-in on your phone. The app waits for up to 3 minutes."
                )
                if (shown.text.isNotBlank()) Text(shown.text, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp))
                if (shown.code) {
                    OutlinedTextField(
                        value = code, onValueChange = { code = it }, label = { Text("Code") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                    )
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !shown.code || code.isNotBlank(), onClick = { manager.answerKpage(shown, if (shown.code) code else null) }) {
                Text(if (shown.code) "Send" else "OK")
            }
        },
        dismissButton = if (shown.code) {
            { TextButton(onClick = { manager.answerKpage(shown, null) }) { Text("Cancel") } }
        } else null,
    )
}

@Composable
fun NpiaSettingsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    val secrets = model.manager.secrets
    var email by remember { mutableStateOf(secrets.get(SecretKey.NPIA_EMAIL).orEmpty()) }
    var password by remember { mutableStateOf("") }
    var hasPassword by remember { mutableStateOf(secrets.get(SecretKey.NPIA_PASSWORD) != null) }
    var hasLoginKey by remember { mutableStateOf(secrets.get(SecretKey.NPIA_LOGIN_KEY) != null) }
    fun reload() {
        email = secrets.get(SecretKey.NPIA_EMAIL).orEmpty()
        hasPassword = secrets.get(SecretKey.NPIA_PASSWORD) != null
        hasLoginKey = secrets.get(SecretKey.NPIA_LOGIN_KEY) != null
    }
    val npia = settings.npia
    fun set(change: (com.shirochi.npia.core.NpiaSettings) -> com.shirochi.npia.core.NpiaSettings) = update { it.copy(npia = change(it.npia)) }
    val signingIn by model.manager.npiaSigningIn.collectAsStateWithLifecycle()
    val signInVersion by model.manager.npiaAuthVersion.collectAsStateWithLifecycle()
    LaunchedEffect(signInVersion) { hasLoginKey = secrets.get(SecretKey.NPIA_LOGIN_KEY) != null }

    val context = LocalContext.current
    var mapped by remember { mutableStateOf(NpiaFontMapping.mapping.size) }
    val mappingImporter = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        val message = runCatching {
            val text = context.contentResolver.openInputStream(uri)?.use { it.readBytes().decodeToString() } ?: error("Could not read the file")
            mapped = NpiaFontMapping.import(text)
            "Font mapping loaded: $mapped characters"
        }.getOrElse { "Font mapping failed: ${it.message}" }
        model.manager.message(message)
    }

    SettingsColumn {
        SectionHeader("Downloads")
        SwitchRow("Download Author Notices", npia.includeNotices, { v -> set { it.copy(includeNotices = v) } })
        SwitchRow("Browser fallback", npia.useBrowserFallback, { v -> set { it.copy(useBrowserFallback = v) } })
        SwitchRow("Auto-login on startup", npia.autoLogin, { v -> set { it.copy(autoLogin = v) } })

        SectionHeader("Font Mapping")
        NavRow("Open...", if (mapped > 0) "$mapped characters mapped" else "No mapping file") {
            mappingImporter.launch(arrayOf("application/json", "text/plain", "application/octet-stream", "*/*"))
        }
        if (mapped > 0) {
            TextButton(onClick = { NpiaFontMapping.clear(); mapped = 0 }, modifier = Modifier.padding(start = 8.dp)) {
                Text("Clear", color = MaterialTheme.colorScheme.error)
            }
        }
        Footnote("The desktop font mapping JSON; npia chapter text is decoded through it.")

        SectionHeader("Account")
        OutlinedTextField(
            value = email, onValueChange = { email = it }, label = { Text("Email") }, singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
        )
        OutlinedTextField(
            value = password, onValueChange = { password = it }, label = { Text(if (hasPassword) "Password (saved)" else "Password") },
            singleLine = true, visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
        )
        Footnote(if (hasLoginKey) "Signed in (session key saved)" else "Not signed in")
        Row(Modifier.padding(start = 8.dp)) {
            TextButton(enabled = !signingIn, onClick = {
                val saved = email.trim()
                // A session key from other credentials must not outlive the change.
                if (saved != secrets.get(SecretKey.NPIA_EMAIL).orEmpty() || password.isNotEmpty()) secrets.set(SecretKey.NPIA_LOGIN_KEY, null)
                secrets.set(SecretKey.NPIA_EMAIL, saved)
                if (password.isNotEmpty()) secrets.set(SecretKey.NPIA_PASSWORD, password)
                password = ""
                reload()
                if (saved.isNotEmpty() && secrets.get(SecretKey.NPIA_PASSWORD) != null) {
                    model.manager.signInToNpia()
                } else {
                    model.manager.message("Account saved")
                }
            }) { Text(if (signingIn) "Signing in…" else "Save and sign in") }
            if (hasLoginKey) {
                TextButton(onClick = {
                    secrets.set(SecretKey.NPIA_LOGIN_KEY, null)
                    reload()
                }) { Text("Forget session key") }
            }
            if (hasPassword || email.isNotEmpty()) {
                TextButton(onClick = {
                    listOf(SecretKey.NPIA_EMAIL, SecretKey.NPIA_PASSWORD, SecretKey.NPIA_LOGIN_KEY).forEach { secrets.set(it, null) }
                    reload()
                }) { Text("Remove account", color = MaterialTheme.colorScheme.error) }
            }
        }
        Footnote("Stored only in encrypted app storage, never in settings files or exports.")

        SectionHeader("Tag search")
        NavRow("Tag search", "Find novel IDs by tag, scrape all novels or read the Top 100, with a live log") { model.push(Route.TagSearch) }
    }
}

// Images

@Composable
fun ImageSettingsScreen(model: AppViewModel, stitchingOnly: Boolean = false) {
    val (settings, update) = settingsState(model)
    val images = settings.images
    fun set(change: (com.shirochi.npia.core.ImageSettings) -> com.shirochi.npia.core.ImageSettings) = update { it.copy(images = change(it.images)) }
    SettingsColumn {
        if (!stitchingOnly) {
            val chapterEnabled = images.compress && !images.saveImageUrlsOnly
            SectionHeader("Chapter images")
            SwitchRow("Skip chapter images (keep cover)", images.skipChapterImages, { v -> set { it.copy(skipChapterImages = v) } })
            if (images.skipChapterImages) {
                Text("Skip images for", Modifier.padding(horizontal = 16.dp))
                Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(false, true).forEach { allSites ->
                        FilterChip(
                            selected = images.skipImagesAllSites == allSites,
                            onClick = { set { it.copy(skipImagesAllSites = allSites) } },
                            label = { Text(if (allSites) "All sites" else "BKR only") },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }
            SwitchRow("Save Image URLs Only", images.saveImageUrlsOnly, { v -> set { it.copy(saveImageUrlsOnly = v) } })
            SwitchRow("Compress chapter images", images.compress, { v -> set { it.copy(compress = v) } })
            ChoiceRow("Format", images.format, ImageFormat.entries, { it.label }, { v -> set { it.copy(format = v) } }, enabled = chapterEnabled)
            StepperRow("Quality", images.quality, 10..100, { v -> set { it.copy(quality = v) } }, step = 5, enabled = chapterEnabled)
            ChoiceRow("Max width", images.maxWidth, com.shirochi.npia.core.IMAGE_WIDTHS, { if (it == 0) "Original" else "$it px" },
                { v -> set { it.copy(maxWidth = v) } }, enabled = chapterEnabled)
            SwitchRow("Convert GIFs", images.convertGifs, { v -> set { it.copy(convertGifs = v) } }, enabled = chapterEnabled)
            SwitchRow("Static images only", images.staticOnly, { v -> set { it.copy(staticOnly = v) } }, enabled = chapterEnabled)
            StepperRow("Image Compression Workers", images.compressionWorkers, 1..8, { v -> set { it.copy(compressionWorkers = v) } }, enabled = chapterEnabled)
            Footnote("Max width scales wider chapter images down when they are compressed; the proportions are kept and smaller images are not enlarged.")
            Footnote("Includes CBZ, Folder and ZIP exports. Animated images keep their animation unless Static images only is on, since Android cannot encode animated WebP or PNG.")

            SectionHeader("Cover")
            SwitchRow("Compress Cover", images.compressCover, { v -> set { it.copy(compressCover = v) } })
            ChoiceRow("Cover format", images.coverFormat, ImageFormat.entries, { it.label }, { v -> set { it.copy(coverFormat = v) } }, enabled = images.compressCover)
            StepperRow("Cover quality", images.coverQuality, 10..100, { v -> set { it.copy(coverQuality = v) } }, step = 5, enabled = images.compressCover)

            SectionHeader("Book")
            OptionalDecimalRow("Recompress to meet target size (MB)", images.recompressTargetMb, 20.0) { v -> set { it.copy(recompressTargetMb = v) } }
            Footnote("The size target re-encodes JPEG and WebP images at lower quality, up to four passes.")
            SectionHeader("Stitching")
        }
        SwitchRow("Stitch Webtoon images", images.stitchImages, { v -> set { it.copy(stitchImages = v) } },
            enabled = !images.saveImageUrlsOnly)
        val canStitch = images.stitchImages && !images.saveImageUrlsOnly
        val unlimited = 32_001f
        val height = images.stitchHeight.coerceIn(0, 32_000)
        var sliderHeight by remember(height) { mutableStateOf(if (height == 0) unlimited else height.toFloat()) }
        var heightText by remember(height) { mutableStateOf(if (height == 0) "" else height.toString()) }
        MiniLabel("Max strip height")
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Slider(
                value = sliderHeight, onValueChange = { sliderHeight = it },
                onValueChangeFinished = { set { it.copy(stitchHeight = if (sliderHeight == unlimited) 0 else sliderHeight.toInt()) } },
                valueRange = 1f..unlimited, enabled = canStitch, modifier = Modifier.weight(1f),
            )
            Text("∞")
            OutlinedTextField(
                value = heightText,
                onValueChange = { typed ->
                    if (typed.length <= 5 && typed.all(Char::isDigit)) {
                        heightText = typed
                        typed.toIntOrNull()?.takeIf { it in 0..32_000 }?.let { value ->
                            set { it.copy(stitchHeight = value) }
                        }
                    }
                },
                label = { Text(if (sliderHeight == unlimited) "Unlimited" else "Height (px)") },
                singleLine = true, enabled = canStitch,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.width(112.dp),
            )
        }
        SwitchRow("Always create chapter subfolders", images.stitchChapterFolders,
            { v -> set { it.copy(stitchChapterFolders = v) } }, enabled = canStitch)
        Footnote("Chapters with multiple stitched strips always get a subfolder.")
    }
}

// Text and PDF

@Composable
fun TextSettingsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    val text = settings.text
    fun set(change: (com.shirochi.npia.core.TextSettings) -> com.shirochi.npia.core.TextSettings) = update { it.copy(text = change(it.text)) }
    SettingsColumn {
        SectionHeader("Text")
        SwitchRow("Remove Leading Spaces", text.stripLeadingSpaces, { v -> set { it.copy(stripLeadingSpaces = v) } })
        SwitchRow("Remove Newlines / <br>", text.removeNewlines, { v -> set { it.copy(removeNewlines = v) } })
        SwitchRow("Blank line after each paragraph", text.blankParagraphLines, { v -> set { it.copy(blankParagraphLines = v) } })
        SwitchRow("Also save HTML", text.saveHtml, { v -> set { it.copy(saveHtml = v) } })
        SectionHeader("PDF")
        SwitchRow("Table of Contents", text.pdfToc, { v -> set { it.copy(pdfToc = v) } })
        SwitchRow("TOC Page Numbers", text.pdfCounterLayout, { v -> set { it.copy(pdfCounterLayout = v) } }, enabled = text.pdfToc)
        SwitchRow("Page Numbers", text.pdfPageNumbers, { v -> set { it.copy(pdfPageNumbers = v) } })
    }
}

// Upload

@Composable
fun UploadSettingsScreen(model: AppViewModel) {
    val (settings, update) = settingsState(model)
    val upload = settings.upload
    fun set(change: (com.shirochi.npia.core.UploadSettings) -> com.shirochi.npia.core.UploadSettings) = update { it.copy(upload = change(it.upload)) }
    var adding by remember { mutableStateOf(false) }
    SettingsColumn {
        SwitchRow("Upload finished files", upload.autoUpload, { v -> set { it.copy(autoUpload = v) } })
        SwitchRow("Copy link to clipboard", upload.copyLinkToClipboard, { v -> set { it.copy(copyLinkToClipboard = v) } })

        SectionHeader("ZIP bundles")
        SwitchRow("Bundle several files into ZIP uploads", upload.zipBundle, { v -> set { it.copy(zipBundle = v) } })
        StepperRow(
            "Largest ZIP (MB)", upload.zipMaxMb.coerceIn(UploadSettings.MIN_ZIP_MAX_MB, UploadSettings.MAX_ZIP_MAX_MB),
            UploadSettings.MIN_ZIP_MAX_MB..UploadSettings.MAX_ZIP_MAX_MB, { v -> set { it.copy(zipMaxMb = v) } },
            step = 128, enabled = upload.zipBundle,
        )
        Footnote(
            "An upload of two or more files is packed into as few ZIPs as fit this size (or the host's own limit, if smaller), " +
                "so you get one link per ZIP instead of one per book. ZIPs are named NovelDB_<number>_EPUBs.zip and keep each book's " +
                "original file name inside. A file bigger than the limit is uploaded by itself.",
        )

        SectionHeader("Hosts, in order")
        upload.hosts.forEachIndexed { index, id ->
            Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                val uploader = UploaderCatalog.uploader(id)
                Column(Modifier.weight(1f)) {
                    Text(uploader?.displayName ?: id)
                    uploader?.let { Text(hostDetails(it), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                }
                TextButton(onClick = { set { it.copy(hosts = it.hosts.move(index, index - 1)) } }, enabled = index > 0) { Text("\u2191") }
                TextButton(onClick = { set { it.copy(hosts = it.hosts.move(index, index + 1)) } }, enabled = index < upload.hosts.lastIndex) { Text("\u2193") }
                TextButton(onClick = { set { it.copy(hosts = it.hosts - id) } }, enabled = upload.hosts.size > 1) { Text("Remove") }
            }
        }
        val available = UploaderCatalog.all.filter { uploader -> upload.hosts.none { UploaderCatalog.uploader(it)?.id == uploader.id } }
        if (available.isNotEmpty()) {
            Box(Modifier.padding(start = 8.dp)) {
                TextButton(onClick = { adding = true }) { Text("Add host") }
                DropdownMenu(expanded = adding, onDismissRequest = { adding = false }) {
                    available.forEach { uploader ->
                        DropdownMenuItem(text = { Text(uploader.displayName) }, onClick = {
                            adding = false
                            set { it.copy(hosts = it.hosts + uploader.id) }
                        })
                    }
                }
            }
        }
        Footnote("If a host refuses the file (too large, offline) the next one is tried.")

        if (upload.hosts.any { UploaderCatalog.uploader(it)?.id == "gdrive" }) {
            SectionHeader("Google Drive")
            val signedIn by model.manager.googleDrive.signedIn.collectAsStateWithLifecycle()
            val signInError by model.manager.googleDrive.signInError.collectAsStateWithLifecycle()
            val context = LocalContext.current
            Text(if (signedIn) "Signed in to Google Drive" else "Sign in to use Google Drive", modifier = Modifier.padding(horizontal = 16.dp))
            Row(Modifier.padding(horizontal = 8.dp)) {
                TextButton(onClick = { context.startActivity(android.content.Intent(context, com.shirochi.npia.app.GoogleDriveSignInActivity::class.java)) }) {
                    Text("Sign in to Google")
                }
                if (signedIn) TextButton(onClick = { model.manager.googleDrive.disconnect() }) { Text("Disconnect") }
            }
            signInError?.let { Text(it, color = MaterialTheme.colorScheme.error,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp)) }
            OutlinedTextField(
                value = upload.googleDriveFolderId.orEmpty(),
                onValueChange = { v -> set { it.copy(googleDriveFolderId = v.trim().ifEmpty { null }) } },
                label = { Text("Folder ID (optional)") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
            )
            Footnote("Uploads use the account authorized above. Files are shared with anyone who has the link.")
        }
    }
}

private fun <T> List<T>.move(from: Int, to: Int): List<T> {
    if (to !in indices || from !in indices) return this
    return toMutableList().apply { add(to, removeAt(from)) }
}

private fun hostDetails(uploader: Uploader): String = buildList {
    add(uploader.maxBytes?.let { "up to ${formatBytes(it)}" } ?: "no size limit listed")
    uploader.retentionSeconds?.let { seconds ->
        add(if (seconds >= 86_400) "kept ${seconds / 86_400} days" else "kept ${maxOf(1, seconds / 3_600)} hours")
    }
    if (uploader.requiresAccount) add("account")
}.joinToString(" \u00b7 ")

private fun formatBytes(bytes: Long): String = when {
    bytes >= 1_000_000_000 -> "${formatNumber(bytes / 100_000_000 / 10.0)} GB"
    bytes >= 1_000_000 -> "${bytes / 1_000_000} MB"
    else -> "${bytes / 1_000} KB"
}

// Catalog site

@Composable
fun CatalogSiteSettingsScreen(model: AppViewModel) {
    val manager = model.manager
    manager.preferencesFlow.collectAsStateWithLifecycle().value
    val current = manager.preferences.catalogUrl
    var address by remember { mutableStateOf(current) }
    // "example.com" becomes "https://example.com"; incomplete addresses such as "https://" cannot be saved.
    val candidate = validCatalogUrl(com.shirochi.npia.webengine.VisibleBrowser.normalize(address))
    fun save() {
        val url = candidate ?: return
        manager.setCatalogUrl(url)
        address = manager.preferences.catalogUrl
    }
    SettingsColumn {
        OutlinedTextField(
            value = address,
            onValueChange = { address = it },
            label = { Text("Catalog site") },
            placeholder = { Text("https://example.com") },
            singleLine = true,
            isError = address.isNotBlank() && candidate == null,
            supportingText = if (address.isNotBlank() && candidate == null) {
                { Text("Enter a full site address, like https://example.com") }
            } else {
                null
            },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { save() }),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
        )
        Row(Modifier.padding(horizontal = 8.dp)) {
            TextButton(onClick = ::save, enabled = candidate != null && candidate != current) { Text("Save") }
            TextButton(
                onClick = {
                    manager.setCatalogUrl(GENERIC_CATALOG_URL)
                    address = GENERIC_CATALOG_URL
                },
                enabled = current != GENERIC_CATALOG_URL,
            ) { Text("Use Generic search") }
        }
        Row(Modifier.padding(horizontal = 8.dp)) {
            TextButton(
                onClick = {
                    manager.setCatalogUrl(DEFAULT_CATALOG_URL)
                    address = DEFAULT_CATALOG_URL
                },
                enabled = current != DEFAULT_CATALOG_URL,
            ) { Text("Use NovelDB") }
            TextButton(
                onClick = {
                    manager.setCatalogUrl(NOVELDB_NEXT_URL)
                    address = NOVELDB_NEXT_URL
                },
                enabled = current != NOVELDB_NEXT_URL,
            ) { Text("Use NovelDB Next") }
        }
        SwitchRow(
            "Send outside links to the link cart",
            manager.preferences.catalogCartLinks,
            { manager.setCatalogCartLinks(it) },
            subtitle = "Applies only to sites other than NovelDB, NovelDB Next and the sites NovelDB downloads from. There, links to other sites read \"Download\" and add the link to the cart. Off: they open in the Browser tab.",
        )
        Footnote(
            "Generic search (the default) searches 1,000+ sites by title, tag or novel ID, shows the top lists, and reads or downloads a book from its details. " +
                "On NovelDB, cards open their details, \"Open novel\" opens the Browser tab, and the link-cart button (bottom left of the cover) adds the book to the Add tab. " +
                "NovelDB Next cards have a link-cart button too, at the bottom right of the cover. " +
                "On the sites NovelDB downloads from, links to other sites open in the Browser tab, and a page it can download gets a floating " +
                "\"Download\" button (bottom right) that adds the page to the cart.",
        )
    }
}

// Browser

@Composable
fun BrowserSettingsScreen(model: AppViewModel) {
    val manager = model.manager
    manager.preferencesFlow.collectAsStateWithLifecycle().value
    val current = BrowserTranslate.language(manager.preferences.translateLanguage)
    SettingsColumn {
        SectionHeader("Translate pages into")
        ChipFlow {
            BrowserTranslate.languages.forEach { language ->
                ToggleChip(language.name, language.code == current.code) { manager.setTranslateLanguage(language.code) }
            }
        }
        Footnote(
            "The Translate button in the Browser tab (文A) shows the page in this language using Google Translate, on the real site, " +
                "so your sign-ins and the download buttons keep working. A site that blocks the translator can be opened as a translated copy instead; " +
                "sign-ins do not apply on the copy.",
        )
    }
}

// Appearance

@Composable
fun AppearanceSettingsScreen(model: AppViewModel) {
    val manager = model.manager
    manager.preferencesFlow.collectAsStateWithLifecycle().value
    val theme = ThemeMode.of(manager.preferences.theme)
    val accent = Accent.of(manager.preferences.accent)
    SettingsColumn {
        SectionHeader("Theme")
        ChipFlow {
            ThemeMode.entries.forEach { mode -> ToggleChip(mode.label, mode == theme) { manager.setTheme(mode.raw) } }
        }
        Footnote("AMOLED is the dark theme with pure-black backgrounds.")
        SectionHeader("Accent")
        ChipFlow {
            Accent.available.forEach { option ->
                FilterChip(
                    selected = option == accent,
                    onClick = { manager.setAccent(option.raw) },
                    label = { Text(option.label, style = MaterialTheme.typography.labelMedium) },
                    leadingIcon = if (option == Accent.WALLPAPER) null else {
                        { Box(Modifier.size(14.dp).background(option.seed, CircleShape)) }
                    },
                    modifier = Modifier.height(32.dp),
                )
            }
        }
        Footnote("Halgakos Rose is the Glossarion theme. Wallpaper follows your phone's wallpaper colours.")
    }
}

// Screen and background: see BackgroundRunningUi.kt.

// Import / export

@Composable
fun ConfigTransferScreen(model: AppViewModel) {
    val manager = model.manager
    val context = LocalContext.current
    var confirmReset by remember { mutableStateOf(false) }
    var pendingExport by remember { mutableStateOf<String?>(null) }

    val importer = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        val message = runCatching {
            val text = context.contentResolver.openInputStream(uri)?.use { it.readBytes().decodeToString() } ?: error("Could not read the file")
            manager.importConfig(text)
        }.getOrElse { "Import failed: ${it.message}" }
        manager.message(message)
    }
    val exporter = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { uri ->
        val text = pendingExport
        pendingExport = null
        if (uri == null || text == null) return@rememberLauncherForActivityResult
        val ok = runCatching { context.contentResolver.openOutputStream(uri, "wt")?.use { it.write(text.toByteArray()) } != null }.getOrDefault(false)
        manager.message(if (ok) "Exported." else "Export failed.")
    }
    fun export(name: String, make: () -> String) {
        runCatching(make).onSuccess {
            pendingExport = it
            exporter.launch(name)
        }.onFailure { manager.message("Export failed: ${it.message}") }
    }

    SettingsColumn {
        SectionHeader("Desktop downloader")
        NavRow("Import desktop config.json or app settings") { importer.launch(arrayOf("application/json", "text/plain", "application/octet-stream", "*/*")) }
        NavRow("Export as desktop config.json") { export("config.json") { manager.exportDesktopConfig() } }
        Footnote("Import merges download, image, text, and source settings. Credentials in the file go to encrypted storage and are never exported.")
        SectionHeader("App settings")
        NavRow("Export app settings") { export("npia-mobile-settings.json") { manager.exportAppSettings() } }
        TextButton(onClick = { confirmReset = true }, modifier = Modifier.padding(start = 8.dp)) {
            Text("Reset all settings", color = MaterialTheme.colorScheme.error)
        }
    }

    if (confirmReset) {
        AlertDialog(
            onDismissRequest = { confirmReset = false },
            title = { Text("Reset all settings to defaults?") },
            confirmButton = {
                TextButton(onClick = {
                    confirmReset = false
                    manager.updateSettings { AppSettings() }
                }) { Text("Reset") }
            },
            dismissButton = { TextButton(onClick = { confirmReset = false }) { Text("Cancel") } },
        )
    }
}

/**
 * The custom engines: Python files with a class Engine (the desktop's format; see the desktop's
 * examples/custom_engine_example.py), run in the app's Python. They are tried in the order's
 * "Custom engines" place, each for the sites it reads.
 */
@Composable
private fun CustomEnginesSection(model: AppViewModel, enableTako: () -> Unit) {
    val context = LocalContext.current
    var refresh by remember { mutableIntStateOf(0) }
    val added = remember(refresh) { CustomEngines.list() }
    var pending by remember { mutableStateOf<Pair<String, ByteArray>?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        runCatching {
            val bytes = context.contentResolver.openInputStream(uri)?.use(CustomEngines::readImport) ?: error("could not read it")
            val name = context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getString(0) else null
            } ?: uri.lastPathSegment ?: "engine.py"
            pending = name to bytes
        }.onFailure { model.manager.message("Could not add the engine: ${it.message}") }
    }
    SectionHeader("Custom engines")
    Footnote("Import a Python engine, a ZIP with one Python engine, a userscript (.user.js), or the Tako Chrome ZIP. " +
        "A userscript reads a link in a hidden page; one that matches every site is asked last, after the generic fallback.")
    added.forEach { engine ->
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(engine.label)
                Text(
                    when {
                        engine.everywhere -> "${engine.fileName} · any site, asked last"
                        engine.sites.isEmpty() -> engine.fileName
                        else -> "${engine.fileName} · ${engine.sites.joinToString(", ")}"
                    },
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            TextButton(onClick = { CustomEngines.remove(engine.id); refresh++ }) { Text("Remove") }
        }
    }
    TextButton(onClick = { picker.launch(arrayOf("*/*")) }, modifier = Modifier.padding(start = 8.dp)) { Text("Add custom engine…") }
    pending?.let { (name, bytes) ->
        AlertDialog(
            onDismissRequest = { pending = null },
            title = { Text("Add a custom engine") },
            text = {
                Text(
                    if (name.endsWith(".js", ignoreCase = true)) "Import $name? A userscript runs in the app's own pages on the links " +
                        "you send it, signed in as you are there, and may make requests through the app. Only add scripts you trust."
                    else "Import $name? Python engines run with the app's access to your downloads and logins. Only add engines you trust."
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    pending = null
                    val message = runCatching { CustomEngines.add(name, bytes) }.fold(
                        { info ->
                            if (info.bundled) {
                                enableTako()
                                "Tako readers enabled."
                            } else "Added ${info.label}" + if (info.sites.isEmpty()) "." else " for ${info.sites.joinToString(", ")}."
                        },
                        { "This file is not an engine: ${it.message}." },
                    )
                    model.manager.message(message)
                    refresh++
                }) { Text("Add") }
            },
            dismissButton = { TextButton(onClick = { pending = null }) { Text("Cancel") } },
        )
    }
}

