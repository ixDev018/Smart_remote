# Preserve JavaScript bridge methods invoked by the embedded PWA WebView
-keepclassmembers class com.remoteplus.remote.RemoteJsBridge {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes *Annotation*
