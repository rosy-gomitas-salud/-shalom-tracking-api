pluginManagement {
    repositories {
        google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/") // espejo de Central (evita HTTP 429)
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/") // espejo de Central (evita HTTP 429)
        mavenCentral()
    }
}
rootProject.name = "ShalomWorker"
include(":app")
include(":inspector")
include(":nativo")
