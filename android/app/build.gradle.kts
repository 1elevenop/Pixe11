import java.util.Properties

plugins {
    id("com.android.application")
}

// The app version has one source, the repo's VERSION file (pc/phonecam/version.py reads it too).
// versionCode follows it: 0.3.0 -> 300, 1.2.10 -> 10210 (minor and patch stay under 100).
val appVersion = rootProject.file("../VERSION").readText().trim()
val appVersionCode = (appVersion.split(".").map { it.toInt() } + listOf(0, 0)).take(3)
    .let { (major, minor, patch) -> major * 10000 + minor * 100 + patch }

android {
    namespace = "dev.phonecam"
    compileSdk = 36

    defaultConfig {
        applicationId = "dev.phonecam"
        minSdk = 28
        targetSdk = 34
        versionCode = appVersionCode
        versionName = appVersion
        // -Ppixe11UpdateUrl=http://<pc>:8000/latest.json points the update check at a test server (testing
        // the one-click installer before a release exists); normal builds leave it empty: GitHub only.
        val updateUrl = (findProperty("pixe11UpdateUrl") as String?).orEmpty()
        buildConfigField("String", "UPDATE_URL", "\"$updateUrl\"")
        manifestPlaceholders["cleartext"] = updateUrl.startsWith("http:").toString()  // a test server's plain http
    }
    buildFeatures { buildConfig = true }

    // Release signing reads android/keystore.properties (gitignored; see docs/android-release.md).
    // Without it, assembleRelease still builds, but the APK is unsigned and will not install.
    val keystoreFile = rootProject.file("keystore.properties")
    signingConfigs {
        if (keystoreFile.exists()) {
            val p = Properties().apply { keystoreFile.inputStream().use { load(it) } }
            create("release") {
                storeFile = rootProject.file(p.getProperty("storeFile"))
                storePassword = p.getProperty("storePassword")
                keyAlias = p.getProperty("keyAlias")
                keyPassword = p.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    sourceSets {
        // Shared golden vectors (protocol/vectors.json) live outside the android tree.
        getByName("test").resources.directories.add("../../protocol")
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("com.google.zxing:core:3.5.4") // the QR decoder only (Apache 2.0, THIRD-PARTY-NOTICES.md)
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
