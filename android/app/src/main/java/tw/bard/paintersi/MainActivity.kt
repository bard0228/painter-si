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
    private lateinit var studioTabBtn: TextView
    private lateinit var colabTabBtn: TextView
    private lateinit var keepAliveBtn: TextView
    private lateinit var reloadBtn: TextView

    private var activeTab: Tab = Tab.STUDIO
    private var filePathCallback: ValueCallback<Array<Uri>>? = null

    private enum class Tab { STUDIO, COLAB }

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

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#0E0F12"))
        }

        val container = FrameLayout(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                0,
                1f
            )
        }

        studioWebView = createPersistentWebView().apply {
            loadUrl(STUDIO_URL)
        }
        colabWebView = createPersistentWebView().apply {
            visibility = View.GONE
            loadUrl(COLAB_URL)
        }

        container.addView(studioWebView)
        container.addView(colabWebView)

        val bottomBar = buildBottomBar()
        root.addView(container)
        root.addView(bottomBar)

        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val sysBars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            v.setPadding(0, sysBars.top, 0, sysBars.bottom)
            insets
        }

        setContentView(root)
        updateTabStyles()
        ensureKeepAliveWithPermission()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                val cur = if (activeTab == Tab.STUDIO) studioWebView else colabWebView
                if (cur.canGoBack()) {
                    cur.goBack()
                } else if (activeTab == Tab.COLAB) {
                    switchTab(Tab.STUDIO)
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

    @SuppressLint("SetJavaScriptEnabled")
    private fun createPersistentWebView(): WebView {
        val wv = WebView(this)
        wv.layoutParams = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT
        )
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
            // Strip "; wv" marker so Google Sign-In & Colab OAuth treat this as standard Chrome Mobile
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
                val popup = WebView(this@MainActivity).apply {
                    settings.javaScriptEnabled = true
                    settings.domStorageEnabled = true
                    settings.userAgentString = parent.settings.userAgentString
                    webViewClient = object : WebViewClient() {
                        override fun shouldOverrideUrlLoading(
                            popupView: WebView?,
                            request: WebResourceRequest?
                        ): Boolean {
                            val targetUrl = request?.url?.toString() ?: return false
                            parent.loadUrl(targetUrl)
                            return true
                        }
                    }
                }
                val transport = resultMsg?.obj as? WebView.WebViewTransport ?: return false
                transport.webView = popup
                resultMsg.sendToTarget()
                return true
            }
        }

        return wv
    }

    private fun buildBottomBar(): LinearLayout {
        val dp = resources.displayMetrics.density
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(Color.parseColor("#181A1E"))
            setPadding((8 * dp).toInt(), (6 * dp).toInt(), (8 * dp).toInt(), (6 * dp).toInt())
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }

        fun makeBtn(text: String, weight: Float): TextView = TextView(this).apply {
            this.text = text
            textSize = 11f
            typeface = Typeface.MONOSPACE
            gravity = Gravity.CENTER
            minHeight = (48 * dp).toInt()
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight).apply {
                marginStart = (3 * dp).toInt()
                marginEnd = (3 * dp).toInt()
            }
        }

        studioTabBtn = makeBtn("01 工作室", 1.1f).apply {
            setOnClickListener { switchTab(Tab.STUDIO) }
        }
        colabTabBtn = makeBtn("02 COLAB", 1.0f).apply {
            setOnClickListener { switchTab(Tab.COLAB) }
        }
        keepAliveBtn = makeBtn("防斷線:開", 1.1f).apply {
            setOnClickListener { toggleKeepAliveService() }
        }
        reloadBtn = makeBtn("重整", 0.7f).apply {
            setTextColor(Color.parseColor("#9A9E9C"))
            setBackgroundColor(Color.parseColor("#0E0F12"))
            setOnClickListener {
                val cur = if (activeTab == Tab.STUDIO) studioWebView else colabWebView
                cur.reload()
            }
        }

        bar.addView(studioTabBtn)
        bar.addView(colabTabBtn)
        bar.addView(keepAliveBtn)
        bar.addView(reloadBtn)
        return bar
    }

    private fun switchTab(tab: Tab) {
        activeTab = tab
        studioWebView.visibility = if (tab == Tab.STUDIO) View.VISIBLE else View.GONE
        colabWebView.visibility = if (tab == Tab.COLAB) View.VISIBLE else View.GONE
        updateTabStyles()
    }

    private fun updateTabStyles() {
        val activeBg = Color.parseColor("#F4F4F0")
        val activeFg = Color.parseColor("#0E0F12")
        val inactiveBg = Color.parseColor("#0E0F12")
        val inactiveFg = Color.parseColor("#9A9E9C")

        if (activeTab == Tab.STUDIO) {
            studioTabBtn.setBackgroundColor(activeBg)
            studioTabBtn.setTextColor(activeFg)
            colabTabBtn.setBackgroundColor(inactiveBg)
            colabTabBtn.setTextColor(inactiveFg)
        } else {
            studioTabBtn.setBackgroundColor(inactiveBg)
            studioTabBtn.setTextColor(inactiveFg)
            colabTabBtn.setBackgroundColor(activeBg)
            colabTabBtn.setTextColor(activeFg)
        }
        updateKeepAliveButtonStyle()
    }

    private fun updateKeepAliveButtonStyle() {
        if (ColabKeepAliveService.isRunning) {
            keepAliveBtn.text = "防斷線:開"
            keepAliveBtn.setBackgroundColor(Color.parseColor("#1D3326"))
            keepAliveBtn.setTextColor(Color.parseColor("#4C7C62"))
        } else {
            keepAliveBtn.text = "防斷線:關"
            keepAliveBtn.setBackgroundColor(Color.parseColor("#0E0F12"))
            keepAliveBtn.setTextColor(Color.parseColor("#B86B4B"))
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
