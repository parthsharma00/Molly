import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "app.molly"
    compileSdk { version = release(37) { minorApiLevel = 2 } }
    defaultConfig {
        applicationId = "app.molly"
        minSdk = 31  // Android 12, the first with on-device speech recognition
        targetSdk = 36
        // Each commit gives a higher number, which is how the phone knows a build is newer. -PappCode=N sets one by hand.
        versionCode = providers.gradleProperty("appCode").orElse(providers.exec { commandLine("git", "rev-list", "--count", "HEAD") }.standardOutput.asText).get().trim().toInt()
        versionName = "0.2"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }
    buildTypes {
        release {
            // Signed with this computer's own debug key: enough to install it yourself, not for a store.
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = false
        }
    }
    buildFeatures { compose = true }
    // CoreTest replays the shared conversations on the device, where the regular expressions are Android's own.
    sourceSets { getByName("androidTest") { assets.directories.add("../../shared") } }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    splits { abi { isEnable = true; reset(); include("arm64-v8a", "x86_64"); isUniversalApk = false } }
    // The shared cases are an input, so changing them runs the tests again.
    testOptions { unitTests.all { it.systemProperty("shared", rootDir.resolve("../shared").path); it.inputs.dir(rootDir.resolve("../shared")) } }
}

kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_17 } }

dependencies {
    implementation(platform("androidx.compose:compose-bom:2026.12.00"))
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.activity:activity-compose:1.13.1")
    implementation("androidx.core:core-ktx:1.20.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.10.0")
    implementation("androidx.work:work-runtime-ktx:2.12.0")
    implementation("com.google.ai.edge.litertlm:litertlm-android:0.21.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20250517")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
