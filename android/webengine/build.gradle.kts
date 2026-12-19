plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.android)
}

android {
    namespace = "com.shirochi.npia.webengine"
    compileSdk = 35
    defaultConfig {
        minSdk = 26
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

dependencies {
    api(project(":core"))
    // OkHttpFetcher and the CookieJar type the app wires to `WebViewCookieJar`.
    api(project(":net"))
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.webkit)
    implementation(libs.coroutines.android)
    implementation("com.google.mlkit:text-recognition-korean:16.0.1")
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.24.2")
    testImplementation(libs.junit)
    testImplementation(libs.coroutines.test)
}
