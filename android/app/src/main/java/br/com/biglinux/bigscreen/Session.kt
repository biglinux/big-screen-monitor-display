package br.com.biglinux.bigscreen

import android.os.ParcelFileDescriptor
import android.os.SystemClock
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.Closeable
import java.io.DataInputStream
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.Socket
import java.security.MessageDigest
import java.security.cert.X509Certificate
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingDeque
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509TrustManager

/** How to reach the computer. */
sealed class Target {
    /** Network (Wi-Fi, Ethernet, a VPN such as Tailscale, USB tethering, adb reverse on 127.0.0.1). */
    class Network(val addresses: List<String>, val port: Int, val serverId: String?, val fingerprint: String?) : Target()

    /** USB accessory (Android Open Accessory): the cable is the channel, no TLS. */
    class Accessory(val fd: ParcelFileDescriptor) : Target()
}

/** How to prove who we are. */
sealed class Pairing {
    object Token : Pairing()                                       // already paired: challenge-response
    class Ticket(val ticket: String, val secret: ByteArray) : Pairing()   // QR code
    object Confirm : Pairing()                                     // code shown on both screens
}

/** Called from the threads of the session given first, which may already have been replaced. */
interface SessionListener {
    /** Nothing is stored or drawn until the person compared the codes: [Session.codesMatch]. */
    fun onPairCode(from: Session, code: String, seconds: Int)
    fun onReady(from: Session, computer: Computer)
    fun onConfig(from: Session, config: JSONObject)
    fun onFrame(from: Session)
    fun onBrightness(from: Session, percent: Int)
    /** Once, unless [Session.close] came first. ``retry``: worth reconnecting automatically. */
    fun onClosed(from: Session, reason: String, message: String, retry: Boolean)
}

/** Diagnostics shown on the phone. */
class SessionStats {
    @Volatile var connectedAt = 0L
    @Volatile var frames = 0L
    @Volatile var rects = 0L
    @Volatile var bytesIn = 0L
    @Volatile var lastDecodeMs = 0
    @Volatile var rttMs = -1
    @Volatile var transport = ""
    @Volatile var address = ""
    val fps = FpsMeter()
}

class FpsMeter {
    private val times = LongArray(64)
    private var count = 0
    private var head = 0

    @Synchronized fun tick(now: Long = SystemClock.elapsedRealtime()) {
        times[head] = now
        head = (head + 1) % times.size
        if (count < times.size) count++
    }

    @Synchronized fun value(now: Long = SystemClock.elapsedRealtime()): Double {
        var n = 0
        var oldest = now
        for (i in 0 until count) {
            val t = times[i]
            if (now - t <= 5000) {
                n++
                if (t < oldest) oldest = t
            }
        }
        return if (n < 2 || now == oldest) 0.0 else (n - 1) * 1000.0 / (now - oldest)
    }
}

/**
 * One connection to a computer, in its own thread. Writes go through a queue
 * drained by a writer thread (never the UI thread); the reader decodes
 * rectangles into [canvas], which belongs to this session, and acknowledges each PRESENT.
 */
class Session(
    private val store: Store,
    private val target: Target,
    private val pairing: Pairing,
    private val hello: JSONObject,
    private val canvas: FrameCanvas,
    private val listener: SessionListener,
) {
    val stats = SessionStats()

    /** The computer that answered, once known. */
    @Volatile var serverId: String? = null
        private set

    /** The computer approved long before the person here did: it may have given up meanwhile. */
    @Volatile var keptWaiting = false
        private set
    private val codesCompared = CountDownLatch(1)
    @Volatile private var codesShown = false
    private val settled = AtomicBoolean(false)       // the pairing was stored, or cancelled: never both
    private val closed = AtomicBoolean(false)
    @Volatile private var lastRx = 0L
    @Volatile private var handshakeDeadline = 0L
    @Volatile private var socket: Closeable? = null
    private var tls: SSLSocket? = null
    @Volatile private var output: OutputStream? = null
    private val queue = LinkedBlockingDeque<ByteArray>(256)
    private var reader: Thread? = null
    private var writer: Thread? = null
    private var pinger: Thread? = null
    private var watchdog: Thread? = null
    private val networkTransport = hello.optString("transport", "wifi")
    private var certFingerprint = ByteArray(0)
    private var pingSent = 0L
    private var pingToken = 0

    fun start() {
        reader = Thread({ runSession() }, "bsmd-session").also { it.start() }
    }

    /** Ends the session (BYE when possible). Safe on the UI thread: the network part runs elsewhere. */
    fun close(reason: String = "closed") {
        if (closed.compareAndSet(false, true)) shutdown(reason)
    }

    /** The person saw the same code on both screens. */
    fun codesMatch() = codesCompared.countDown()

    /** The session ended by itself: tells the listener, without waiting for a thread that may be blocked. */
    private fun end(reason: String, message: String, retry: Boolean) {
        if (!closed.compareAndSet(false, true)) return
        shutdown(reason)
        listener.onClosed(this, reason, message, retry)
    }

    private fun shutdown(reason: String) {
        val out = output
        writer?.interrupt()
        pinger?.interrupt()
        watchdog?.interrupt()
        codesCompared.countDown()
        // However it ends while the codes are compared, nothing is stored here: a computer that has
        // already allowed this phone undoes the pairing.
        val said = if (codesShown && settled.compareAndSet(false, true)) "cancelled" else reason
        Thread({
            // In a thread of its own: a computer that stopped reading blocks every write, and
            // the connection must close all the same.
            val bye = Thread({
                try {
                    if (out != null) write(out, Bsdp.json(Bsdp.BYE, JSONObject().put("reason", said)))
                } catch (error: Exception) {
                    // already gone
                }
            }, "bsmd-bye").also { it.start() }
            bye.join(BYE_TIMEOUT_MS)
            closeSocket()
        }, "bsmd-close").start()
    }

    private fun closeSocket() {
        try {
            socket?.close()
        } catch (error: Exception) {
            // already closed
        }
    }

    // ------------------------------------------------------------ sending (any thread)
    fun send(data: ByteArray, droppable: Boolean = false) {
        if (closed.get()) return
        if (droppable && queue.size > 64) return            // a flood of moves: keep the newest only
        queue.offer(data)
    }

    fun touch(kind: Int, x: Int, y: Int) = send(Bsdp.touch(kind, x, y, SystemClock.uptimeMillis()),
        droppable = kind == Bsdp.TOUCH_MOVE)

    fun view(w: Int, h: Int) = send(Bsdp.json(Bsdp.VIEW, JSONObject().put("w", w).put("h", h)))

    fun command(obj: JSONObject) = send(Bsdp.json(Bsdp.COMMAND, obj))

    fun setting(key: String, value: Any) = command(JSONObject().put("cmd", "set").put("key", key).put("value", value))

    fun sendStats(extra: JSONObject) = send(Bsdp.json(Bsdp.STATS, extra))

    // ------------------------------------------------------------ session thread
    private fun runSession() {
        try {
            val channel = when (target) {
                is Target.Accessory -> overCable(target)
                is Target.Network -> overNetwork(target)
            }
            watchdog?.interrupt()
            tls?.soTimeout = READ_TIMEOUT_MS
            stats.connectedAt = SystemClock.elapsedRealtime()
            startWriter(channel.output)
            startPinger()
            listener.onReady(this, channel.computer)
            loop(channel.input)
        } catch (rejected: Rejected) {
            end(rejected.reason, rejected.detail,
                rejected.reason in setOf("busy", "rate_limited", "shutdown", "closed", "paused"))
        } catch (other: OtherComputer) {
            end(other.reason, other.detail, other.retry)
        } catch (error: Bsdp.ProtocolException) {
            end("protocol", error.message ?: "", false)
        } catch (error: IOException) {
            end("io", error.message ?: error.javaClass.simpleName, true)
        } catch (error: Exception) {
            end("error", error.toString(), true)
        } finally {
            canvas.release()
        }
    }

    private class Rejected(val reason: String, val detail: String) : Exception(reason)

    /**
     * Not the computer this phone knows or was sent to (``certificate`` or ``other_computer``).
     * [retry]: it was only at some of the addresses, and the others did not answer.
     */
    private class OtherComputer(val reason: String, val detail: String, val retry: Boolean = false) : Exception(reason)

    /** After the handshake. */
    private class Channel(val input: DataInputStream, val output: OutputStream, val computer: Computer)

    companion object {
        /** Long enough for a VPN's first packet (Tailscale may relay it before a direct path exists). */
        const val CONNECT_TIMEOUT_MS = 8000
        private const val READ_TIMEOUT_MS = 30000
        private const val ANSWER_TIMEOUT_MS = 15000

        /** The computer waits 120 s for the person to compare the codes. */
        private const val DECISION_TIMEOUT_MS = 130000
        private const val BYE_TIMEOUT_MS = 500L
    }

    private fun overCable(accessory: Target.Accessory): Channel {
        stats.transport = "usb-accessory"
        stats.address = "USB"
        socket = accessory.fd
        if (closed.get()) {                              // close() found nothing to close yet
            closeSocket()
            throw IOException("closed")
        }
        startWatchdog()
        val fd = accessory.fd.fileDescriptor
        return handshake(FileInputStream(fd), BufferedOutputStream(FileOutputStream(fd), 65536))
    }

    /**
     * Another computer at one of the addresses (the same private address in someone else's
     * network) only rules that address out; the others, a VPN for example, are still tried.
     */
    private fun overNetwork(network: Target.Network): Channel {
        var addresses = network.addresses.distinct()
        var refused: OtherComputer? = null
        while (true) {
            val winner = try {
                race(addresses, network.port)
            } catch (error: IOException) {
                throw refused?.let { OtherComputer(it.reason, it.detail, retry = true) } ?: error
            }
            try {
                val (input, out) = secure(winner.socket, winner.address, network)
                return handshake(input, out)
            } catch (other: OtherComputer) {
                closeSocket()
                refused = other
                addresses = addresses - winner.address
                if (addresses.isEmpty()) throw other      // every one of them
            }
        }
    }

    /** Neither a read nor a write on the cable has a timeout: this ends a handshake nobody answers. */
    private fun startWatchdog() {
        handshakeDeadline = SystemClock.elapsedRealtime() + ANSWER_TIMEOUT_MS
        watchdog = Thread({
            try {
                while (true) {
                    val remaining = handshakeDeadline - SystemClock.elapsedRealtime()
                    if (remaining <= 0) break
                    Thread.sleep(remaining)
                }
                end("io", "no answer over the USB cable", true)
            } catch (error: InterruptedException) {
                // connected, or closing
            }
        }, "bsmd-watchdog").also { it.start() }
    }

    private class Winner(val socket: Socket, val address: String)

    /**
     * Connects to every known address of the computer at once and keeps the first that answers.
     * One after the other, each address out of reach (the home network seen from the street) cost
     * a whole timeout before the VPN address was even tried. Local addresses start first, so at
     * home the direct network wins over Tailscale; away, the VPN answers while they hang.
     */
    private fun race(addresses: List<String>, port: Int): Winner {
        if (closed.get()) throw IOException("closed")
        if (addresses.isEmpty()) throw IOException("no address")
        val results = LinkedBlockingQueue<Any>()
        val pending = Collections.synchronizedList(ArrayList<Socket>())
        val decided = AtomicBoolean(false)
        fun closeAll(except: Socket?) {
            decided.set(true)
            synchronized(pending) {
                for (candidate in pending) {
                    if (candidate !== except) {
                        try { candidate.close() } catch (error: IOException) { }
                    }
                }
            }
        }
        socket = Closeable { closeAll(null) }            // close() during the race stops every attempt
        for (address in addresses) {
            Thread({
                val outcome: Any = try {
                    Thread.sleep(Net.startDelay(address))
                    val raw = Socket()
                    pending.add(raw)
                    if (decided.get()) {
                        raw.close()
                        IOException("not needed")
                    } else {
                        raw.connect(InetSocketAddress(address, port), CONNECT_TIMEOUT_MS)
                        if (decided.compareAndSet(false, true)) Winner(raw, address)
                        else {
                            raw.close()
                            IOException("not needed")
                        }
                    }
                } catch (error: IOException) {
                    IOException("$address: ${error.message ?: error.javaClass.simpleName}", error)
                } catch (error: Exception) {
                    IOException("$address: $error", error)
                }
                results.offer(outcome)
            }, "bsmd-connect").start()
        }
        val deadline = SystemClock.elapsedRealtime() + CONNECT_TIMEOUT_MS + Net.VPN_HEAD_START_MS + 2000
        var last: IOException? = null
        var answers = 0
        while (answers < addresses.size) {
            answers++
            val remaining = deadline - SystemClock.elapsedRealtime()
            val outcome = if (remaining > 0) results.poll(remaining, TimeUnit.MILLISECONDS) else null
            if (outcome is Winner) {
                closeAll(outcome.socket)
                socket = outcome.socket
                if (closed.get()) {
                    try { outcome.socket.close() } catch (error: IOException) { }
                    throw IOException("closed")
                }
                return outcome
            }
            if (outcome == null) break
            last = outcome as? IOException ?: last
            if (closed.get()) break
        }
        closeAll(null)
        throw if (closed.get()) IOException("closed") else last ?: IOException("connection timed out")
    }

    private fun secure(raw: Socket, address: String, target: Target.Network): Pair<InputStream, OutputStream> {
        raw.tcpNoDelay = true
        raw.keepAlive = true
        val trust = PinningTrustManager()
        val context = SSLContext.getInstance("TLS")
        context.init(null, arrayOf(trust), null)
        val ssl = context.socketFactory.createSocket(raw, address, target.port, true) as SSLSocket
        tls = ssl
        // The plain socket first: closing it frees a write blocked in the TLS one.
        socket = Closeable {
            raw.close()
            ssl.close()
        }
        val wanted = ssl.supportedProtocols.filter { it == "TLSv1.2" || it == "TLSv1.3" }
        if (wanted.isNotEmpty()) ssl.enabledProtocols = wanted.toTypedArray()
        ssl.soTimeout = ANSWER_TIMEOUT_MS
        ssl.startHandshake()
        val fp = trust.fingerprint ?: throw IOException("no certificate")
        // A link may name a computer this phone knows with a fingerprint of its own: both must hold.
        val stored = target.serverId?.let { store.computer(it) }?.fingerprint
        if (!listOf(target.fingerprint, stored).all { Trust.certificateHolds(it, B64.encode(fp)) }) {
            throw OtherComputer("certificate", "the computer's certificate changed")
        }
        certFingerprint = fp
        stats.address = address
        val local = localInterface(raw)
        stats.transport = when {
            address == "127.0.0.1" || raw.inetAddress?.isLoopbackAddress == true -> "usb-adb"
            local.startsWith("rndis") || local.startsWith("ncm") || local.startsWith("usb") -> "usb-tether"
            Net.isCgnat(raw.inetAddress?.hostAddress ?: address) || Net.isVpnInterface(local) -> "vpn"
            else -> networkTransport
        }
        return Pair(ssl.inputStream, BufferedOutputStream(ssl.outputStream, 65536))
    }

    /** Name of the phone's interface this connection leaves through (tun0 for Tailscale, rndis0 for tethering). */
    private fun localInterface(raw: Socket): String = try {
        NetworkInterface.getByInetAddress(raw.localAddress)?.name ?: ""
    } catch (error: Exception) {
        ""
    }

    private fun write(out: OutputStream, data: ByteArray) {
        synchronized(out) {
            out.write(data)
            out.flush()
        }
    }

    private fun handshake(stream: InputStream, out: OutputStream): Channel {
        output = out
        val input = DataInputStream(BufferedInputStream(stream, 65536))
        val clientNonce = SecureBox.nonce(24)
        val codeNonce = SecureBox.nonce(32)
        hello.put("transport", stats.transport)
        hello.put("nonce", B64.encode(clientNonce))
        hello.put("commit", B64.encode(Bsdp.commitment(codeNonce)))
        write(out, Bsdp.json(Bsdp.HELLO, hello))
        val challenge = expect(input, Bsdp.CHALLENGE).json()
        val answered = challenge.optString("server_id")
        serverId = answered
        val net = target as? Target.Network
        val expectedId = net?.serverId
        if (!expectedId.isNullOrEmpty() && expectedId != answered) {
            throw OtherComputer("other_computer", "a different computer answered at this address")
        }
        val known = store.computer(answered)
        val pin = known?.fingerprint ?: ""
        val seen = if (certFingerprint.isEmpty()) "" else B64.encode(certFingerprint)
        if (!Trust.certificateHolds(pin, seen)) {
            // A link, a typed address or the discovery named a computer this phone already knows.
            throw OtherComputer("certificate", "the computer's certificate changed")
        }
        val serverNonce = B64.decode(challenge.optString("nonce"))
        val deviceId = hello.getString("device_id")
        val token = store.token(answered)
        val knownThere = challenge.optString("need") == "auth"
        val proof = Trust.proof(ticket = pairing is Pairing.Ticket, mayPair = pairing !is Pairing.Token,
            knownThere = knownThere, hasToken = token != null,
            pinned = pin.isNotEmpty(), cable = target is Target.Accessory)
        if (proof == Trust.Proof.TOKEN && token != null) {
            write(out, Bsdp.json(Bsdp.AUTH, JSONObject()
                .put("proof", B64.encode(Bsdp.authProof(token, serverNonce, clientNonce, deviceId)))
                .put("channel", B64.encode(Bsdp.channelProof(token, serverNonce, clientNonce, deviceId,
                    certFingerprint)))))
        } else if (proof == Trust.Proof.TICKET && pairing is Pairing.Ticket) {
            write(out, Bsdp.json(Bsdp.PAIR, JSONObject().put("method", "ticket").put("ticket", pairing.ticket)
                .put("proof", B64.encode(Bsdp.pairProof(pairing.secret, serverNonce, clientNonce, deviceId)))))
        } else if (proof == Trust.Proof.CODES) {
            val commitment = challenge.optString("sas_commit")
            if (commitment.isEmpty()) {
                throw Rejected("old_computer", "the computer does not commit to its code nonce")
            }
            write(out, Bsdp.json(Bsdp.PAIR, JSONObject().put("method", "confirm").put("reveal", B64.encode(codeNonce))))
            val wait = expect(input, Bsdp.PAIR_WAIT).json()
            val serverCodeNonce = B64.decode(wait.optString("sas_nonce"))
            val code = Bsdp.sas(certFingerprint, serverNonce, clientNonce, deviceId, codeNonce, serverCodeNonce)
            if (B64.encode(Bsdp.commitment(serverCodeNonce)) != commitment || wait.optString("code") != code) {
                // Another certificate was in the way: never pair through it.
                throw Rejected("mitm", "the codes do not match")
            }
            codesShown = true
            listener.onPairCode(this, code, wait.optInt("timeout", 120))
        } else {
            throw Rejected("unknown_device", "this phone is no longer paired with the computer")
        }
        val waitMs = if (proof == Trust.Proof.CODES) DECISION_TIMEOUT_MS else ANSWER_TIMEOUT_MS
        val deadline = SystemClock.elapsedRealtime() + waitMs
        val welcome = expect(input, Bsdp.WELCOME, waitMs).json()
        if (proof == Trust.Proof.CODES) waitForThePerson(deadline)
        val newToken = welcome.optString("token")
        val announcedPin = welcome.optString("fp")
        val proven = token != null && MessageDigest.isEqual(B64.decode(welcome.optString("proof")),
            Bsdp.welcomeProof(token, serverNonce, clientNonce, deviceId, newToken, announcedPin))
        val newPin = Trust.pinAfter(proof, knownThere, pin, seen, announcedPin, hasToken = token != null,
            newToken = newToken.isNotEmpty(), proven = proven)
            ?: throw OtherComputer("certificate", "the computer did not prove that it is the paired one")
        if (newToken.isNotEmpty()) store.setToken(answered, B64.decode(newToken))
        // The computer tells where else it can be reached (home network, Tailscale): remembered,
        // so a phone paired at home finds it through the VPN anywhere without typing an address.
        val announced = welcome.optJSONArray("addresses")?.let { list ->
            (0 until minOf(list.length(), Net.MAX_ADDRESSES)).map { list.optString(it) }
        } ?: emptyList()
        val addresses = Net.merge(stats.address.ifEmpty { null }, announced, known?.addresses ?: emptyList(),
            net?.addresses ?: emptyList())
        val computer = Computer(answered, challenge.optString("name", "Linux").take(40), newPin, addresses,
            net?.port ?: known?.port ?: DEFAULT_PORT, System.currentTimeMillis(), stats.transport, welcome.optString("display_id"))
        store.save(computer)
        store.lastServer = answered
        return Channel(input, out, computer)
    }

    /** Whoever answered may be in the middle and approve itself: only the person here can tell. */
    private fun waitForThePerson(deadline: Long) {
        keptWaiting = codesCompared.count > 0L
        handshakeDeadline = deadline + ANSWER_TIMEOUT_MS       // the cable's watchdog leaves it to this wait
        val compared = codesCompared.await(deadline - SystemClock.elapsedRealtime(), TimeUnit.MILLISECONDS)
        if (closed.get()) throw IOException("closed")
        if (!compared) throw Rejected("expired", "nobody confirmed the code on this phone")
        if (!settled.compareAndSet(false, true)) throw IOException("closed")
    }

    private fun expect(input: DataInputStream, kind: Int, waitMs: Int = ANSWER_TIMEOUT_MS): Bsdp.Message {
        val deadline = SystemClock.elapsedRealtime() + waitMs
        handshakeDeadline = deadline
        tls?.soTimeout = waitMs
        while (true) {
            val msg = Bsdp.read(input, 64 * 1024)
            when (msg.kind) {
                kind -> return msg
                Bsdp.REJECT -> {
                    val body = msg.json()
                    throw Rejected(body.optString("reason", "denied"), body.optString("message"))
                }
                Bsdp.PING -> output?.let { write(it, Bsdp.token(Bsdp.PONG, Bsdp.tokenOf(msg.payload))) }
                Bsdp.BYE -> throw Rejected(msg.json().optString("reason", "closed"), "")
                else -> throw Bsdp.ProtocolException("unexpected message ${msg.kind} during the handshake")
            }
            if (SystemClock.elapsedRealtime() > deadline) throw IOException("handshake timed out")
        }
    }

    private fun loop(input: DataInputStream) {
        while (!closed.get()) {
            val msg = Bsdp.read(input)
            lastRx = SystemClock.elapsedRealtime()
            stats.bytesIn += msg.payload.size + Bsdp.HEADER_SIZE
            when (msg.kind) {
                Bsdp.RECT -> {
                    canvas.apply(msg.payload)
                    stats.rects++
                }
                Bsdp.PRESENT -> {
                    val present = Bsdp.present(msg.payload)
                    val decodeMs = canvas.present()
                    stats.lastDecodeMs = decodeMs
                    stats.frames++
                    stats.fps.tick()
                    send(Bsdp.presented(present.frameId, decodeMs, 0))
                    listener.onFrame(this)
                }
                Bsdp.CONFIG -> listener.onConfig(this, msg.json())
                Bsdp.BRIGHTNESS -> if (msg.payload.isNotEmpty()) {
                    listener.onBrightness(this, msg.payload[0].toInt() and 0xFF)
                }
                Bsdp.PING -> send(Bsdp.token(Bsdp.PONG, Bsdp.tokenOf(msg.payload)))
                Bsdp.PONG -> if (Bsdp.tokenOf(msg.payload) == pingToken) {
                    stats.rttMs = (SystemClock.elapsedRealtime() - pingSent).toInt()
                }
                Bsdp.BYE -> {
                    val why = try { msg.json().optString("reason", "closed") } catch (e: Exception) { "closed" }
                    throw Rejected(why, "")
                }
                else -> { }       // newer messages from a newer computer: ignored
            }
        }
    }

    private fun startWriter(out: OutputStream) {
        writer = Thread({
            try {
                while (!closed.get()) {
                    val data = queue.poll(1, TimeUnit.SECONDS) ?: continue
                    write(out, data)
                }
            } catch (error: InterruptedException) {
                // closing
            } catch (error: IOException) {
                closeSocket()                      // the reader may still find out why
            }
        }, "bsmd-writer").also { it.start() }
    }

    /** PING every 5 s of silence; 20 s without anything from the computer ends the session. */
    private fun startPinger() {
        lastRx = SystemClock.elapsedRealtime()
        pinger = Thread({
            try {
                while (!closed.get()) {
                    Thread.sleep(5000)
                    val now = SystemClock.elapsedRealtime()
                    if (now - lastRx > 20000) {
                        end("io", "the computer stopped answering", true)
                        break
                    }
                    pingToken = (now and 0x7FFFFFFF).toInt()
                    pingSent = now
                    send(Bsdp.token(Bsdp.PING, pingToken))
                    sendStats(JSONObject().put("fps", stats.fps.value()).put("decode_ms", stats.lastDecodeMs)
                        .put("uptime_s", (now - stats.connectedAt) / 1000))
                }
            } catch (error: InterruptedException) {
                // closing
            }
        }, "bsmd-ping").also { it.start() }
    }
}

/**
 * The computer's certificate is self-signed (no CA can vouch for a PC on a home network), so the
 * platform's trust store cannot validate it. Trust comes from pinning instead: the session compares
 * this fingerprint with the one from the QR code or a previous pairing, and a first pairing by
 * confirmation only succeeds when both screens show the same code, which covers this fingerprint.
 * With a pin nothing is sent before that check; without one the first message, with this phone's
 * name, model and installation id, goes out before the codes are compared (docs/android/09-seguranca.md).
 */
@android.annotation.SuppressLint("CustomX509TrustManager", "TrustAllX509TrustManager")
class PinningTrustManager : X509TrustManager {
    @Volatile var fingerprint: ByteArray? = null

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        throw java.security.cert.CertificateException("no client certificates")
    }

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        val leaf = chain?.firstOrNull() ?: throw java.security.cert.CertificateException("no certificate")
        fingerprint = MessageDigest.getInstance("SHA-256").digest(leaf.encoded)
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = arrayOf()
}
