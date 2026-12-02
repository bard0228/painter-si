package tw.bard.paintersi

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Message
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat

class MainActivity : AppCompatActivity() {

    private lateinit var studioWebView: WebView
    private lateinit var colabWebView: WebView
    private lateinit var colabOverlay: LinearLayout
    private lateinit var keepAliveBtn: TextView

    private var isColabOpen = false
    private var filePathCallback: ValueCallback<Array<Uri>>? = null

    private val filePickerLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val callback = filePathCallback ?: return@registerForActivityResult
        filePathCallback = null
        if (result.resultCode != Activity.RESULT_OK || result.data == null) {
            callback.onReceiveValue(null)
            return@registerForActivityResult
        }
        val data = result.data!!
        val uris = mutableListOf<Uri>()
        data.clipData?.let { clip ->
            for (i in 0 until clip.itemCount) {
                clip.getItemAt(i).uri?.let { uris.add(it) }
            }
        }
        if (uris.isEmpty()) {
            data.data?.let { uris.add(it) }
        }
        callback.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
    }

    private val notifPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { _ ->
        startKeepAliveService()
    }

    inner class NativeBridge {
        @JavascriptInterface
        fun isNativeApp(): Boolean = true

        @JavascriptInterface
        fun openColab() {
            runOnUiThread { showColabOverlay() }
        }

        @JavascriptInterface
        fun closeColab() {
            runOnUiThread { hideColabOverlay() }
        }

        @JavascriptInterface
        fun isKeepAliveRunning(): Boolean = ColabKeepAliveService.isRunning
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)

        val root = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#0E0F12"))
        }

        studioWebView = createPersistentWebView().apply {
            addJavascriptInterface(NativeBridge(), "PainterSiNative")
            loadUrl(STUDIO_URL)
        }
        root.addView(
            studioWebView,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        )

        colabOverlay = buildColabOverlay()
        colabOverlay.visibility = View.GONE
        root.addView(
            colabOverlay,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        )

        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val sysBars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            v.setPadding(0, sysBars.top, 0, sysBars.bottom)
            insets
        }

        setContentView(root)
        ensureKeepAliveWithPermission()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (isColabOpen) {
                    if (colabWebView.canGoBack()) {
                        colabWebView.goBack()
                    } else {
                        hideColabOverlay()
                    }
                    return
                }
                if (studioWebView.canGoBack()) {
                    studioWebView.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
    }

    override fun onResume() {
        super.onResume()
        updateKeepAliveButtonStyle()
    }

    private fun makeArchBorder(fillHex: String, strokeHex: String): android.graphics.drawable.GradientDrawable {
        val px = Math.max(1, (1 * resources.displayMetrics.density).toInt())
        return android.graphics.drawable.GradientDrawable().apply {
            shape = android.graphics.drawable.GradientDrawable.RECTANGLE
            cornerRadius = 0f
            setColor(Color.parseColor(fillHex))
            setStroke(px, Color.parseColor(strokeHex))
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun attachTactileScale(view: View) {
        view.setOnTouchListener { v, event ->
            when (event.action) {
                android.view.MotionEvent.ACTION_DOWN ->
                    v.animate().scaleX(0.96f).scaleY(0.96f).setDuration(90).start()
                android.view.MotionEvent.ACTION_UP,
                android.view.MotionEvent.ACTION_CANCEL ->
                    v.animate().scaleX(1f).scaleY(1f).setDuration(140).start()
            }
            false
        }
    }

    private fun buildColabOverlay(): LinearLayout {
        val dp = resources.displayMetrics.density
        val wrapper = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#0E0F12"))
        }

        val topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(Color.parseColor("#0E0F12"))
            setPadding((12 * dp).toInt(), (8 * dp).toInt(), (12 * dp).toInt(), (8 * dp).toInt())
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }

        fun makeBtn(text: String, weight: Float): TextView = TextView(this).apply {
            this.text = text
            textSize = 11f
            typeface = Typeface.MONOSPACE
            letterSpacing = 0.08f
            gravity = Gravity.CENTER
            minHeight = (48 * dp).toInt()
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight).apply {
                marginStart = (3 * dp).toInt()
                marginEnd = (3 * dp).toInt()
            }
            attachTactileScale(this)
        }

        val backBtn = makeBtn("← 返回 01 閘道", 1.3f).apply {
            background = makeArchBorder("#181A1E", "#45FFFFFF")
            setTextColor(Color.parseColor("#F4F4F0"))
            setOnClickListener { hideColabOverlay() }
        }

        keepAliveBtn = makeBtn("防斷線 · ON", 1.15f).apply {
            setOnClickListener { toggleKeepAliveService() }
        }

        val reloadBtn = makeBtn("重整", 0.65f).apply {
            background = makeArchBorder("#14171A", "#24FFFFFF")
            setTextColor(Color.parseColor("#9A9E9C"))
            setOnClickListener { colabWebView.reload() }
        }

        topBar.addView(backBtn)
        topBar.addView(keepAliveBtn)
        topBar.addView(reloadBtn)

        val divider = View(this).apply {
            setBackgroundColor(Color.parseColor("#24FFFFFF"))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                Math.max(1, (1 * dp).toInt())
            )
        }

        colabWebView = createPersistentWebView().apply {
            loadUrl(COLAB_URL)
        }

        wrapper.addView(topBar)
        wrapper.addView(divider)
        wrapper.addView(
            colabWebView,
            LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                0,
                1f
            )
        )
        return wrapper
    }

    private fun showColabOverlay() {
        isColabOpen = true
        colabOverlay.visibility = View.VISIBLE
        updateKeepAliveButtonStyle()
    }

    private fun hideColabOverlay() {
        isColabOpen = false
        colabOverlay.visibility = View.GONE
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun createPersistentWebView(): WebView {
        val wv = WebView(this)
        wv.setBackgroundColor(Color.parseColor("#0E0F12"))

        val cookieMgr = CookieManager.getInstance()
        cookieMgr.setAcceptCookie(true)
        cookieMgr.setAcceptThirdPartyCookies(wv, true)

        wv.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            allowFileAccess = true
            allowContentAccess = true
            mediaPlaybackRequiresUserGesture = false
            mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            setSupportMultipleWindows(true)
            javaScriptCanOpenWindowsAutomatically = true
            userAgentString = userAgentString
                .replace("; wv", "")
                .replace("Version/4.0 ", "")
        }

        wv.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView?,
                request: WebResourceRequest?
            ): Boolean {
                val url = request?.url?.toString() ?: return false
                if (url.startsWith("http://") || url.startsWith("https://")) {
                    return false
                }
                return try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                    true
                } catch (_: Throwable) {
                    true
                }
            }
        }

        wv.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback

                val intent = fileChooserParams?.createIntent() ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "image/*"
                }
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                return try {
                    filePickerLauncher.launch(intent)
                    true
                } catch (_: Throwable) {
                    this@MainActivity.filePathCallback = null
                    false
                }
            }

            override fun onCreateWindow(
                view: WebView?,
                isDialog: Boolean,
                isUserGesture: Boolean,
                resultMsg: Message?
            ): Boolean {
                val parent = view ?: return false
                val dialog = android.app.Dialog(
                    this@MainActivity,
                    android.R.style.Theme_Black_NoTitleBar_Fullscreen
                )
                val popup = WebView(this@MainActivity).apply {
                    setBackgroundColor(Color.parseColor("#0E0F12"))
                    CookieManager.getInstance().setAcceptCookie(true)
                    CookieManager.getInstance().setAcceptThirdPartyCookies(this, true)
                    settings.javaScriptEnabled = true
                    settings.domStorageEnabled = true
                    settings.databaseEnabled = true
                    settings.userAgentString = parent.settings.userAgentString
                    webViewClient = WebViewClient()
                    webChromeClient = object : WebChromeClient() {
                        override fun onCloseWindow(window: WebView?) {
                            dialog.dismiss()
                            destroy()
                        }
                    }
                }
                dialog.setContentView(popup)
                dialog.setOnCancelListener { popup.destroy() }
                dialog.show()
                val transport = resultMsg?.obj as? WebView.WebViewTransport ?: return false
                transport.webView = popup
                resultMsg.sendToTarget()
                return true
            }
        }

        return wv
    }

    private fun updateKeepAliveButtonStyle() {
        if (!::keepAliveBtn.isInitialized) return
        if (ColabKeepAliveService.isRunning) {
            keepAliveBtn.text = "防斷線 · ON"
            keepAliveBtn.background = makeArchBorder("#111E17", "#4C7C62")
            keepAliveBtn.setTextColor(Color.parseColor("#7EB896"))
        } else {
            keepAliveBtn.text = "防斷線 · OFF"
            keepAliveBtn.background = makeArchBorder("#1C1412", "#B86B4B")
            keepAliveBtn.setTextColor(Color.parseColor("#E29578"))
        }
    }

    private fun ensureKeepAliveWithPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) {
                notifPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                return
            }
        }
        startKeepAliveService()
    }

    private fun toggleKeepAliveService() {
        if (ColabKeepAliveService.isRunning) {
            stopService(Intent(this, ColabKeepAliveService::class.java))
            keepAliveBtn.postDelayed({ updateKeepAliveButtonStyle() }, 150)
        } else {
            ensureKeepAliveWithPermission()
        }
    }

    private fun startKeepAliveService() {
        val intent = Intent(this, ColabKeepAliveService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
        keepAliveBtn.postDelayed({ updateKeepAliveButtonStyle() }, 150)
    }

    companion object {
        private const val STUDIO_URL = "https://bard0228.github.io/painter-si/"
        private const val COLAB_URL =
            "https://colab.research.google.com/drive/1DzdpBk43rJfUxXusNWFHZ3zFswzeC2Zg"
    }
}
