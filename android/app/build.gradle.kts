plugins {
    id("com.android.application")
}

android {
    namespace = "dev.phonecam"
    compileSdk = 36

    defaultConfig {
        applicationId = "dev.phonecam"
        minSdk = 28
        targetSdk = 34
        versionCode = 1
        versionName = "0.1.0"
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
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
