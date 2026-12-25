package br.com.biglinux.bigscreen

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.hardware.usb.UsbManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.DisplayMetrics
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import java.lang.ref.WeakReference
import java.util.UUID
import kotlin.random.Random

/**
 * The display: the computer's theme over the whole screen. Connects on start,
 * disconnects on stop (no background service, no wake lock: the screen stays
 * on through the window flag only while a session runs), reconnects with
 * backoff and when a network comes back, never shows an old frame as current.
 */
class DisplayActivity : Activity(), SessionListener, DisplayView.Listener {
    private lateinit var store: Store
    private lateinit var display: DisplayView
    private lateinit var overlayPanel: ScrollView
    private lateinit var overlay: LinearLayout
    private lateinit var overlayTitle: TextView
    private lateinit var overlayText: TextView
    private lateinit var overlayCode: TextView
    private lateinit var overlayProgress: ProgressBar
    private lateinit var overlayButtons: LinearLayout
    private lateinit var menuButton: ImageButton
    private var canvas = FrameCanvas()           // of the current session, which releases it
    private val handler = Handler(Looper.getMainLooper())
    @Volatile private var session: Session? = null
    private var target: Target? = null
    private var pairing: Pairing = Pairing.Token
    private var fromOutside = false              // see Route
    private var linkRefused = false              // it led elsewhere: back to the stored addresses
    private var question: Route? = null          // waits for the person's answer
    private var questionDialog: AlertDialog? = null

    /** The phone was opened by the USB cable: tried first at each connection, then the network. */
    private var cable = false
    private var cableSilent = false              // the last attempt over the cable got no answer
    private val pendingSettings = LinkedHashMap<String, Any>()    // chosen while not connected
    private var brightness = -1                  // percent the computer asked for in this session
    private var lastProblem = ""
    private var serverId: String? = null
    private var reached: String? = null          // the computer of the last session that got through
    private var computerName = ""
    private var attempts = 0
    private var started = false
    private var reconnectPending = false
    private val reconnect = Runnable { if (reconnectPending) connect() }
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private var config = JSONObject()
    private var viewW = 0
    private var viewH = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = Store(this)
        setContentView(build())
        // After Android ended the process, the intent may be from before the cable was plugged in, or
        // lead to a computer that was new then.
        val saved = savedInstanceState?.getString(STATE_REACHED)?.takeIf { store.computer(it) != null }
        if (saved != null) {
            setIntent(if (savedInstanceState?.getBoolean(STATE_CABLE) == true) {
                Intent(this, DisplayActivity::class.java).setAction(UsbManager.ACTION_USB_ACCESSORY_ATTACHED)
            } else {
                forComputer(this, saved)
            })
        }
        follow(intent)
        reached = saved
        if (cable) serverId = saved
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(STATE_REACHED, reached)
        outState.putBoolean(STATE_CABLE, cable)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val followed = follow(intent)
        if (!started) return
        if (followed) restart() else ask()
    }

    override fun onStart() {
        super.onStart()
        started = true
        activeRef = WeakReference(this)
        applyImmersive()
        watchNetwork(true)
        display.post {
            ask()
            connect()
        }
    }

    override fun onResume() {
        super.onResume()
        applyBrightness()                        // the option may have changed in Settings
    }

    override fun onStop() {
        super.onStop()
        started = false
        if (activeRef?.get() === this) activeRef = null
        handler.removeCallbacksAndMessages(null)
        watchNetwork(false)
        questionDialog?.dismiss()                // asked again when the person comes back
        session?.close("paused")                 // with a code on the screen this cancels the pairing
        session = null
        canvas.clear()
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) applyImmersive()
    }

    // ------------------------------------------------------------ layout
    private fun build(): View {
        val c = this
        val root = FrameLayout(c)
        display = DisplayView(c)
        display.canvas = canvas
        display.listener = this
        root.addView(display, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
            FrameLayout.LayoutParams.MATCH_PARENT))
        overlay = Ui.column(c, 24).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            // Screen readers read state changes (connecting, code, disconnected) as they happen.
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        overlay.addView(ImageView(c).apply {
            setImageResource(R.drawable.logo)
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }, LinearLayout.LayoutParams(Ui.dp(c, 72), Ui.dp(c, 72)))
        overlayTitle = Ui.text(c, "", 20f, R.color.text, true).apply {
            gravity = Gravity.CENTER
            setTextColor(0xFFF5F5F7.toInt())
            setPadding(0, Ui.dp(c, 12), 0, Ui.dp(c, 4))
        }
        overlayText = Ui.body(c, "").apply {
            gravity = Gravity.CENTER
            setTextColor(0xFFB4B4BC.toInt())
        }
        overlayCode = Ui.text(c, "", 40f, R.color.text, true).apply {
            gravity = Gravity.CENTER
            setTextColor(0xFFF6D32D.toInt())
            letterSpacing = 0.15f
            visibility = View.GONE
        }
        overlayProgress = ProgressBar(c).apply { isIndeterminate = true }
        overlayButtons = LinearLayout(c).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, Ui.dp(c, 8), 0, 0)
        }
        overlay.addView(overlayTitle)
        overlay.addView(overlayText)
        overlay.addView(overlayCode)
        overlay.addView(overlayProgress, LinearLayout.LayoutParams(Ui.dp(c, 36), Ui.dp(c, 36)).apply {
            topMargin = Ui.dp(c, 16)
        })
        overlay.addView(overlayButtons, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT))
        overlayPanel = ScrollView(c).apply {
            background = Ui.rounded(c, R.color.overlay, 28)
            addView(this@DisplayActivity.overlay)
        }
        root.addView(overlayPanel, FrameLayout.LayoutParams(overlayWidth(resources.displayMetrics.widthPixels),
            FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.CENTER))
        menuButton = ImageButton(c).apply {
            setImageResource(R.drawable.ic_more)
            setColorFilter(0xFFFFFFFF.toInt())
            background = Ui.rounded(c, R.color.overlay, 24)
            contentDescription = getString(R.string.menu_settings_button)
            visibility = View.GONE               // not only transparent, or it would take the theme's touches
            setOnClickListener { showMenu() }
        }
        root.addView(menuButton, FrameLayout.LayoutParams(Ui.dp(c, 48), Ui.dp(c, 48), Gravity.TOP or Gravity.END)
            .apply {
                topMargin = Ui.dp(c, 16)
                marginEnd = Ui.dp(c, 16)
            })
        return root
    }

    private fun overlayWidth(available: Int) = minOf(Ui.dp(this, 460), available - Ui.dp(this, 32))

    private fun showOverlay(title: String, text: String, busy: Boolean, code: String? = null,
                            buttons: List<Pair<String, () -> Unit>> = emptyList()) {
        overlayPanel.visibility = View.VISIBLE
        overlayTitle.text = title
        overlayText.text = text
        overlayText.visibility = if (text.isEmpty()) View.GONE else View.VISIBLE
        overlayProgress.visibility = if (busy) View.VISIBLE else View.GONE
        overlayCode.visibility = if (code == null) View.GONE else View.VISIBLE
        overlayCode.text = code?.let { "${it.take(3)} ${it.drop(3)}" } ?: ""
        overlayCode.contentDescription = code?.toCharArray()?.joinToString(" ") ?: ""
        overlayButtons.removeAllViews()
        for ((label, action) in buttons) {
            overlayButtons.addView(Ui.button(this, label, primary = overlayButtons.childCount == 0) { action() },
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = Ui.dp(this@DisplayActivity, 8) })
        }
        // The arrow keys do not leave a focused picture that fills the screen. With a code on the
        // screen the last button, which cancels: a key already on its way must not confirm it.
        overlayButtons.getChildAt(if (code == null) 0 else buttons.size - 1)?.requestFocus()
    }

    private fun hideOverlay() {
        overlayPanel.visibility = View.GONE
    }

    // ------------------------------------------------------------ intents
    /**
     * Where an intent leads, before anything changes. [target] is null for the USB cable.
     * [fromOutside]: another app or a web page chose the address, not the person in this app.
     */
    private class Route(val intent: Intent, val serverId: String?, val name: String, val target: Target.Network?,
                        val pairing: Pairing, val fromOutside: Boolean)

    /**
     * Goes where [intent] leads; false when it changed nothing: it leads nowhere (the session in
     * progress stays), or to a computer this phone does not know, which the person did not choose
     * in this app. Any web page or app can send such a link: [ask] comes first, and until then
     * nothing is sent to that address.
     */
    private fun follow(intent: Intent): Boolean {
        val route = route(intent)
        if (route == null) {
            if (intent.data != null) Ui.toast(this, R.string.link_incomplete)
            return false
        }
        val known = route.serverId?.let { store.computer(it) } != null
        question = if (known || !route.fromOutside) null else route
        if (question == null) take(route)
        return question == null
    }

    private fun take(route: Route) {
        questionDialog?.dismiss()
        setIntent(route.intent)
        cable = route.target == null
        cableSilent = false
        pendingSettings.clear()
        serverId = route.serverId
        reached = null
        fromOutside = route.fromOutside
        linkRefused = false
        computerName = route.name
        target = route.target
        pairing = route.pairing
    }

    private fun ask() {
        val route = question ?: return
        questionDialog?.dismiss()
        questionDialog = AlertDialog.Builder(this).setTitle(R.string.unknown_title)
            .setMessage(getString(R.string.unknown_text, route.name,
                route.target?.addresses.orEmpty().joinToString(", ")))
            .setPositiveButton(R.string.connect) { _, _ ->
                question = null
                take(route)
                restart()
            }
            .setNegativeButton(android.R.string.cancel) { dialog, _ -> dialog.cancel() }
            .setOnCancelListener {
                question = null
                if (target == null && !cable) goHome()
            }
            .show()
    }

    private fun route(intent: Intent): Route? {
        if (intent.action == UsbManager.ACTION_USB_ACCESSORY_ATTACHED) {
            // The token is for the network, once the cable is gone.
            return Route(intent, null, getString(R.string.connect_usb), null, Pairing.Token, fromOutside = false)
        }
        val data: Uri? = intent.data
        if (data != null) return linkRoute(intent, data)
        val known = intent.getStringExtra(EXTRA_SERVER)?.let { store.computer(it) }
        if (known != null) {
            val given = intent.getStringExtra(EXTRA_ADDRESS)
            val addresses = (listOfNotNull(given) + known.addresses).distinct()
            return Route(intent, known.serverId, known.name, networkTarget(known, addresses), pairingFor(known),
                fromOutside = given != null && !chosen(intent))
        }
        val addresses = Net.usable(intent.getStringArrayExtra(EXTRA_ADDRESSES)?.filterNotNull().orEmpty())
        if (addresses.isEmpty()) return null
        val hint = intent.getStringExtra(EXTRA_SERVER_HINT)
        return Route(intent, hint, addresses.first(), Target.Network(addresses,
            intent.getIntExtra(EXTRA_PORT, DEFAULT_PORT), hint, intent.getStringExtra(EXTRA_FP)), Pairing.Confirm,
            fromOutside = !chosen(intent))
    }

    private fun chosen(intent: Intent) = intent.getStringExtra(EXTRA_CHOSEN) == chosenHere

    /** A bsmd://pair link, usually from the QR code; null when something is missing in it. */
    private fun linkRoute(intent: Intent, data: Uri): Route? {
        if (data.scheme != "bsmd" || data.host != "pair") return null
        val addresses = Net.usable((data.getQueryParameter("a") ?: "").split(","))
        val port = (data.getQueryParameter("p") ?: "$DEFAULT_PORT").toIntOrNull()
        val ticket = data.getQueryParameter("t") ?: ""
        val secret = try {
            B64.decode(data.getQueryParameter("s") ?: "")
        } catch (error: IllegalArgumentException) {
            ByteArray(0)
        }
        if (addresses.isEmpty() || port == null || port !in 1..65535 || ticket.length != 16 || secret.size < 16) return null
        val id = data.getQueryParameter("id")
        val name = Net.readableName(data.getQueryParameter("n") ?: "").ifEmpty { "Linux" }
        return Route(intent, id, name, Target.Network(addresses, port, id, data.getQueryParameter("fp")),
            Pairing.Ticket(ticket, secret), fromOutside = true)
    }

    private fun pairingFor(known: Computer) =
        if (store.token(known.serverId) != null) Pairing.Token else Pairing.Confirm

    private fun networkTarget(known: Computer, addresses: List<String> = known.addresses) =
        Target.Network(addresses, known.port, known.serverId, known.fingerprint)

    /** Opened again for each session, since a session closes its descriptor; null when it cannot be. */
    private fun openCable(): Target? = try {
        val manager = getSystemService(Context.USB_SERVICE) as UsbManager
        manager.accessoryList?.firstOrNull()?.let { manager.openAccessory(it) }?.let { Target.Accessory(it) }
    } catch (error: Exception) {
        null                                     // unplugged meanwhile, or no permission for it
    }

    private fun cablePlugged(): Boolean =
        !(getSystemService(Context.USB_SERVICE) as? UsbManager)?.accessoryList.isNullOrEmpty()

    private fun cableTarget(): Target? {
        val network = serverId?.let { store.computer(it) }?.let { networkTarget(it) }
        return if (cableSilent && network != null) network else openCable() ?: network
    }

    // ------------------------------------------------------------ session
    private fun connect() {
        if (!started || session != null) return
        reconnectPending = false
        handler.removeCallbacks(reconnect)
        if (cable) target = cableTarget()
        val t = target
        if (t == null && cable && store.bool(MainActivity.PREF_AUTO, true)) {
            scheduleReconnect(getString(R.string.reason_usb))
            return
        }
        if (t == null && question != null) {
            showOverlay(getString(R.string.app_name), "", false)       // behind the question
            return
        }
        if (t == null) {
            val buttons = ArrayList<Pair<String, () -> Unit>>()
            if (cable) buttons.add(getString(R.string.retry) to { retry() })
            buttons.add(getString(R.string.choose_computer) to { goHome() })
            showOverlay(getString(R.string.state_disconnected),
                getString(if (cable) R.string.reason_usb else R.string.choose_computer), false, buttons = buttons)
            return
        }
        viewW = display.safeWidth.takeIf { it > 0 } ?: resources.displayMetrics.widthPixels
        viewH = display.safeHeight.takeIf { it > 0 } ?: resources.displayMetrics.heightPixels
        showOverlay(getString(R.string.state_connecting, computerName), "", true)
        canvas = FrameCanvas()                   // its own: an earlier session may still be painting
        display.canvas = canvas
        // On the cable: the token when paired, otherwise the codes on both screens.
        val s = Session(store, t, if (t is Target.Accessory) Pairing.Confirm else pairing, hello(t), canvas, this)
        session = s
        s.start()
    }

    private fun retry() {
        attempts = 0
        cableSilent = false
        connect()
    }

    private fun restart() {
        session?.close("closed")
        session = null
        canvas.clear()
        display.invalidate()
        attempts = 0
        connect()
    }

    @Suppress("DEPRECATION")
    private fun hello(t: Target): JSONObject {
        val metrics = DisplayMetrics()
        windowManager.defaultDisplay.getRealMetrics(metrics)
        // The view too: right after the phone was turned or unfolded its size may be the old one.
        canvas.maxSide = maxOf(maxOf(metrics.widthPixels, metrics.heightPixels), maxOf(viewW, viewH))
        val version = try {
            packageManager.getPackageInfo(packageName, 0).versionName ?: "1"
        } catch (error: PackageManager.NameNotFoundException) {
            "1"
        }
        return JSONObject()
            .put("proto", Bsdp.VERSION).put("device_id", store.deviceId).put("name", store.deviceName)
            .put("model", Build.MODEL ?: "").put("manufacturer", Build.MANUFACTURER ?: "")
            .put("android", Build.VERSION.RELEASE ?: "").put("sdk", Build.VERSION.SDK_INT)
            .put("app_version", version)
            .put("screen", JSONObject().put("w", metrics.widthPixels).put("h", metrics.heightPixels))
            .put("view", JSONObject().put("w", viewW).put("h", viewH))
            .put("density", metrics.densityDpi)
            .put("formats", org.json.JSONArray(Bsdp.FORMATS))
            .put("touch", packageManager.hasSystemFeature(PackageManager.FEATURE_TOUCHSCREEN))
            .put("brightness", true).put("battery", true)
            .put("transport", if (t is Target.Accessory) "usb-accessory" else networkTransport())
    }

    @Suppress("DEPRECATION")
    private fun networkTransport(): String {
        val manager = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            val caps = manager.getNetworkCapabilities(manager.activeNetwork) ?: return "other"
            return when {
                caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
                caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
                else -> "other"
            }
        }
        return when (manager.activeNetworkInfo?.type) {
            ConnectivityManager.TYPE_ETHERNET -> "ethernet"
            ConnectivityManager.TYPE_WIFI -> "wifi"
            else -> "other"
        }
    }

    /** [buttons]: what the person can do about [why] meanwhile. */
    private fun scheduleReconnect(why: String, buttons: List<Pair<String, () -> Unit>> = emptyList()) {
        if (!started || reconnectPending) return
        reconnectPending = true
        attempts++
        val delay = longArrayOf(1000, 2000, 4000, 8000, 15000, 30000)[minOf(attempts - 1, 5)]
        showOverlay(getString(R.string.state_reconnecting, attempts), why, true,
            buttons = buttons + (getString(R.string.choose_computer) to { goHome() }))
        handler.postDelayed(reconnect, delay)
    }

    private fun watchNetwork(on: Boolean) {
        val manager = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        if (on && networkCallback == null) {
            val callback = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    // A network came back: try now instead of waiting for the backoff.
                    handler.post(reconnect)
                }
            }
            try {
                // VPNs too: a request without this skips them, so Tailscale coming up never
                // triggered the reconnection away from home.
                val request = NetworkRequest.Builder()
                    .removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build()
                manager.registerNetworkCallback(request, callback)
                networkCallback = callback
            } catch (error: Exception) {
                // without ACCESS_NETWORK_STATE on some ROMs: backoff only
            }
        } else if (!on) {
            networkCallback?.let { try { manager.unregisterNetworkCallback(it) } catch (e: Exception) { } }
            networkCallback = null
        }
    }

    // ------------------------------------------------------------ SessionListener (session threads)
    override fun onPairCode(from: Session, code: String, seconds: Int) = runOnUiThread {
        if (from !== session) return@runOnUiThread
        // The code must stay readable while the person walks to the computer.
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val cancel = getString(android.R.string.cancel) to { goHome() }
        val match = getString(R.string.codes_match) to {
            showOverlay(getString(R.string.state_allow), getString(R.string.pair_allow_text), true, code, listOf(cancel))
            from.codesMatch()
        }
        showOverlay(getString(R.string.state_pairing), getString(R.string.pair_code_text), false, code,
            listOf(match, cancel))
    }

    override fun onReady(from: Session, computer: Computer) = runOnUiThread {
        if (from !== session) return@runOnUiThread
        attempts = 0
        cableSilent = false
        linkRefused = false
        serverId = computer.serverId
        reached = computer.serverId
        computerName = computer.name
        pairing = Pairing.Token
        showOverlay(computer.name, getString(R.string.state_waiting_frame), true)
        onViewSize(display.safeWidth, display.safeHeight)
        for ((key, value) in pendingSettings) from.setting(key, value)
        pendingSettings.clear()
    }

    override fun onConfig(from: Session, config: JSONObject) = runOnUiThread {
        if (from !== session) return@runOnUiThread
        this.config = config
        lastConfig = config
        requestedOrientation = when (config.optString("orientation")) {
            "portrait" -> ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
            "reverse_landscape" -> ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
            "reverse_portrait" -> ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT
            "auto" -> ActivityInfo.SCREEN_ORIENTATION_FULL_SENSOR
            else -> ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
        }
        if (config.optBoolean("keep_screen_on", true)) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        display.touchEnabled = config.optBoolean("touch", true)
        scheduleBurnIn()
    }

    override fun onFrame(from: Session) {
        if (from !== session) return
        if (overlayPanel.visibility == View.VISIBLE) runOnUiThread { if (from === session) hideOverlay() }
        display.postInvalidate()
    }

    override fun onBrightness(from: Session, percent: Int) = runOnUiThread {
        if (from !== session) return@runOnUiThread
        brightness = percent
        applyBrightness()
    }

    /** The computer's choice while it is connected and allowed to choose, otherwise the phone's own. */
    private fun applyBrightness() {
        val attrs = window.attributes
        attrs.screenBrightness = if (session != null && brightness >= 0 && store.bool(PREF_BRIGHTNESS, true)) {
            (brightness / 100f).coerceIn(0.02f, 1f)
        } else {
            WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        }
        window.attributes = attrs
    }

    override fun onClosed(from: Session, reason: String, message: String, retry: Boolean) = runOnUiThread {
        if (from !== session) return@runOnUiThread
        session = null
        brightness = -1
        applyBrightness()
        canvas.clear()                     // never keep showing an old frame as if it were current
        display.invalidate()
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val text = (if (linkRefused) getString(R.string.reason_link) + "\n" else "") + reasonText(from, reason)
        lastProblem = "$text ($reason $message".trimEnd() + ")"
        if (!started) return@runOnUiThread
        val id = from.serverId ?: serverId
        if (reason == "expired" && pairing is Pairing.Ticket && id != null && store.token(id) != null) {
            // Android delivers the same link again (Recents, a recreated activity): its code was
            // already used, by this phone.
            pairing = Pairing.Token
            connect()
            return@runOnUiThread
        }
        if (retry && from.keptWaiting && from.stats.connectedAt != 0L &&
            SystemClock.elapsedRealtime() - from.stats.connectedAt < 15_000) {
            connect()                       // paired; the computer gave up while the code was compared here
            return@runOnUiThread
        }
        if (fromOutside && reason in setOf("certificate", "other_computer")) {
            val known = (if (reason == "certificate") id else serverId)?.let { store.computer(it) }
            if (known != null && known.addresses.isNotEmpty()) {
                // Whatever the link led to is not that computer, which stays where it was found before.
                fromOutside = false
                linkRefused = true
                serverId = known.serverId
                computerName = known.name
                target = networkTarget(known)
                pairing = pairingFor(known)
                connect()
                return@runOnUiThread
            }
        }
        // Without an answer over the cable the network has its turn, then the cable again.
        cableSilent = target is Target.Accessory && from.stats.connectedAt == 0L && retry
        val cableIsNext = cable && target is Target.Network && cablePlugged()
        val buttons = ArrayList<Pair<String, () -> Unit>>()
        if (reason in setOf("unknown_device", "revoked", "auth_failed")) {
            buttons.add(getString(R.string.pair_again) to {
                id?.let { store.forgetToken(it) }       // the computer would only refuse it again
                pairing = Pairing.Confirm
                retry()
            })
        } else if (reason == "certificate" && !fromOutside && !linkRefused && id != null && store.computer(id) != null) {
            buttons.add(getString(R.string.forget_this) to { forget(id) })
        }
        if ((retry || cableIsNext) && store.bool(MainActivity.PREF_AUTO, true)) {
            scheduleReconnect(text, buttons)
            return@runOnUiThread
        }
        if (buttons.isEmpty() && reason !in setOf("certificate", "mitm", "other_computer", "disabled")) {
            buttons.add(getString(R.string.retry) to { retry() })
        }
        buttons.add(getString(R.string.choose_computer) to { goHome() })
        showOverlay(getString(R.string.state_disconnected), text, false, buttons = buttons)
    }

    private fun forget(id: String) {
        val computer = store.computer(id) ?: return
        AlertDialog.Builder(this).setMessage(getString(R.string.forget_confirm, computer.name))
            .setPositiveButton(R.string.forget) { _, _ ->
                store.forget(id)
                goHome()
            }
            .setNegativeButton(android.R.string.cancel, null).show()
    }

    private fun reasonText(from: Session, reason: String): String {
        val neverConnected = from.stats.connectedAt == 0L && reason in setOf("io", "error")
        val address = (target as? Target.Network)?.addresses?.firstOrNull()
        return when {
            !neverConnected -> reasonText(reason)
            address != null -> getString(R.string.reason_no_answer, address)
            else -> getString(R.string.reason_usb)
        }
    }

    private fun reasonText(reason: String): String = getString(when (reason) {
        "denied" -> R.string.reason_denied
        "expired" -> R.string.reason_expired
        "auth_failed" -> R.string.reason_auth_failed
        "unknown_device" -> R.string.reason_unknown_device
        "revoked" -> R.string.reason_revoked
        "disabled" -> R.string.reason_disabled
        "replaced" -> R.string.reason_replaced
        "certificate" -> R.string.reason_certificate
        "mitm" -> R.string.reason_mitm
        "other_computer" -> R.string.reason_other_computer
        "protocol" -> R.string.reason_protocol
        "busy" -> R.string.reason_busy
        "rate_limited" -> R.string.reason_rate_limited
        "shutdown" -> R.string.reason_shutdown
        "version" -> R.string.reason_version
        "old_computer" -> R.string.reason_old_computer
        else -> R.string.reason_io
    })

    // ------------------------------------------------------------ DisplayView.Listener (UI thread)
    override fun onTouch(kind: Int, x: Int, y: Int) {
        session?.touch(kind, x, y)
    }

    override fun onViewSize(w: Int, h: Int) {
        if (w <= 0 || h <= 0) return
        overlayPanel.post {                      // not in the middle of the layout that called this
            overlayPanel.layoutParams = overlayPanel.layoutParams.apply { width = overlayWidth(w) }
        }
        if (session != null && (w != viewW || h != viewH)) {
            viewW = w
            viewH = h
            canvas.maxSide = maxOf(canvas.maxSide, w, h)      // a foldable phone opened: a larger screen
            session?.view(w, h)
        }
    }

    override fun onAppMenu() = showMenu()

    override fun onAnyTouch() {
        if (store.bool(PREF_PRESENTATION, false)) return
        menuButton.animate().cancel()
        menuButton.alpha = 0.85f
        menuButton.visibility = View.VISIBLE
        menuButton.animate().alpha(0f).setStartDelay(3500).setDuration(600)
            .withEndAction { menuButton.visibility = View.GONE }.start()
    }

    // ------------------------------------------------------------ menu, burn-in, immersive
    private fun showMenu() {
        val items = ArrayList<Pair<String, () -> Unit>>()
        session?.let { s ->
            items.add(getString(R.string.menu_theme_menu) to { s.command(JSONObject().put("cmd", "menu")) })
            items.add(getString(R.string.menu_prev_theme) to { s.command(JSONObject().put("cmd", "theme_prev")) })
            items.add(getString(R.string.menu_next_theme) to { s.command(JSONObject().put("cmd", "theme_next")) })
        }
        items.add(getString(R.string.settings) to { startActivity(Intent(this, SettingsActivity::class.java)) })
        items.add(getString(R.string.menu_diagnostics) to { diagnostics() })
        items.add(getString(R.string.menu_disconnect) to { goHome() })
        AlertDialog.Builder(this).setTitle(computerName)
            .setItems(items.map { it.first }.toTypedArray()) { _, which -> items[which].second() }.show()
    }

    private fun diagnostics() {
        val s = session
        val stats = s?.stats
        val uptime = if (stats != null && stats.connectedAt > 0) (SystemClock.elapsedRealtime() - stats.connectedAt) / 1000 else 0
        val lines = arrayListOf(
            getString(R.string.diag_computer) to computerName,
            getString(R.string.diag_transport) to (stats?.let { "${it.transport} ${it.address}".trim() } ?: "—"),
            getString(R.string.diag_uptime) to String.format(java.util.Locale.ROOT, "%d:%02d:%02d", uptime / 3600,
                uptime / 60 % 60, uptime % 60),
            getString(R.string.diag_fps) to String.format(java.util.Locale.ROOT, "%.1f", stats?.fps?.value() ?: 0.0),
            getString(R.string.diag_frames) to "${stats?.frames ?: 0} (${stats?.rects ?: 0})",
            getString(R.string.diag_decode) to "${stats?.lastDecodeMs ?: 0} ms",
            getString(R.string.diag_latency) to (stats?.rttMs?.takeIf { it >= 0 }?.let { "$it ms" } ?: "—"),
            getString(R.string.diag_traffic) to String.format(java.util.Locale.ROOT, "%.1f MB",
                (stats?.bytesIn ?: 0L) / 1048576.0),
            getString(R.string.diag_resolution) to "${canvas.width}×${canvas.height} → ${display.safeWidth}×${display.safeHeight}",
            getString(R.string.diag_last_error) to lastProblem.ifEmpty { "—" })
        if (serverId?.let { store.tokenUnprotected(it) } == true) lines.add(getString(R.string.diag_unprotected) to "")
        lines.add(getString(R.string.version, appVersion(), Bsdp.VERSION) to "")
        AlertDialog.Builder(this).setTitle(R.string.menu_diagnostics)
            .setMessage(lines.joinToString("\n") { (k, v) -> if (v.isEmpty()) k else "$k: $v" })
            .setPositiveButton(R.string.close, null).show()
    }

    private fun appVersion(): String = try {
        packageManager.getPackageInfo(packageName, 0).versionName ?: "?"
    } catch (error: PackageManager.NameNotFoundException) {
        "?"
    }

    private val burnIn = object : Runnable {
        override fun run() {
            val max = Ui.dp(this@DisplayActivity, 4)
            display.shiftX = Random.nextInt(-max, max + 1)
            display.shiftY = Random.nextInt(-max, max + 1)
            display.invalidate()
            handler.postDelayed(this, 120_000)
        }
    }

    private fun scheduleBurnIn() {
        handler.removeCallbacks(burnIn)
        if (config.optBoolean("burn_in", true)) {
            handler.postDelayed(burnIn, 120_000)
        } else {
            display.shiftX = 0
            display.shiftY = 0
        }
    }

    @Suppress("DEPRECATION")
    private fun applyImmersive() {
        display.belowBars = store.bool(PREF_IMMERSIVE, true)
        if (!display.belowBars) {
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_VISIBLE
            return
        }
        window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_FULLSCREEN
            or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN)
    }

    private fun goHome() {
        session?.close("closed")
        session = null
        startActivity(Intent(this, MainActivity::class.java).putExtra(MainActivity.EXTRA_STAY, true)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP))
        finish()
    }

    companion object {
        const val EXTRA_SERVER = "server_id"
        const val EXTRA_SERVER_HINT = "server_hint"
        const val EXTRA_ADDRESS = "address"
        const val EXTRA_ADDRESSES = "addresses"
        const val EXTRA_PORT = "port"
        const val EXTRA_FP = "fingerprint"

        /** Marks the addresses the person chose here, with a value that other apps cannot know. */
        private const val EXTRA_CHOSEN = "chosen"
        private const val STATE_REACHED = "reached"
        private const val STATE_CABLE = "cable"
        private val chosenHere = UUID.randomUUID().toString()
        const val PREF_BRIGHTNESS = "computer_brightness"
        const val PREF_IMMERSIVE = "immersive"
        const val PREF_PRESENTATION = "presentation"

        /** The running display (the settings screen talks to its session); weak: never keeps it alive. */
        @Volatile private var activeRef: WeakReference<DisplayActivity>? = null
        @Volatile var lastConfig: JSONObject? = null

        fun connected(): Boolean = activeRef?.get()?.session != null

        /** Send an option to the computer, at once or as soon as it is connected again; false without a display. */
        fun setting(key: String, value: Any): Boolean {
            val display = activeRef?.get() ?: return false
            val s = display.session
            if (s != null && s.stats.connectedAt > 0) s.setting(key, value) else display.pendingSettings[key] = value
            return true
        }

        fun forComputer(context: Context, serverId: String, address: String? = null): Intent =
            Intent(context, DisplayActivity::class.java).putExtra(EXTRA_SERVER, serverId).also {
                if (address != null) it.putExtra(EXTRA_ADDRESS, address).putExtra(EXTRA_CHOSEN, chosenHere)
            }

        fun forAddress(context: Context, addresses: List<String>, port: Int, serverId: String?,
                       fingerprint: String?): Intent =
            Intent(context, DisplayActivity::class.java).putExtra(EXTRA_ADDRESSES, addresses.toTypedArray())
                .putExtra(EXTRA_PORT, port).putExtra(EXTRA_SERVER_HINT, serverId).putExtra(EXTRA_FP, fingerprint)
                .putExtra(EXTRA_CHOSEN, chosenHere)
    }
}
