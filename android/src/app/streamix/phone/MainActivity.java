package app.streamix.phone;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.SystemClock;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.Set;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Оболочка вокруг страницы, которую раздаёт Streamix на компьютере: сама находит компьютер
 * в домашней сети и показывает эту страницу на весь экран.
 */
public class MainActivity extends Activity {
    private static final int DISCOVERY_PORT = 8764;
    private static final int RETRY_MS = 3000;  // пока компьютера нет, ищем снова сами
    private static final String COOKIE = "streamix";

    private WebView web;
    private FrameLayout root;
    private LinearLayout splash;
    private long started;
    private static final int PICK_IMAGE = 1;
    private ValueCallback<Uri[]> picking;  // страница ждёт выбранную картинку
    private boolean active;  // приложение на экране: свёрнутое сеть не опрашивает
    private final Runnable retry = () -> connect(true);
    private SharedPreferences prefs;
    private boolean searching;
    private boolean loaded;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("app", MODE_PRIVATE);
        root = new FrameLayout(this);
        web = new WebView(this);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        web.setBackgroundColor(0);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                if ("streamix".equals(url.getScheme())) {
                    command(url.getHost(), url.getLastPathSegment());
                    return true;
                }
                // только страница своего компьютера
                return !saved().equals(url.getAuthority());
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                hideSplash();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (request.isForMainFrame()) {
                    showLocal("missing");
                    searchLater();
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> result,
                    FileChooserParams params) {
                if (picking != null) {
                    picking.onReceiveValue(null);
                }
                picking = result;
                try {
                    startActivityForResult(params.createIntent(), PICK_IMAGE);
                } catch (ActivityNotFoundException error) {
                    picking = null;
                    return false;
                }
                return true;
            }
        });
        settings.setUserAgentString(settings.getUserAgentString() + " StreamixApp");
        root.addView(web);
        splash = splashScreen();
        root.addView(splash);
        paint(prefs.getString("theme", "classic"));
        // Страница не должна заезжать под часы, полоску жестов и клавиатуру.
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets taken = insets.getInsets(
                        WindowInsets.Type.systemBars() | WindowInsets.Type.ime());
                view.setPadding(taken.left, taken.top, taken.right, taken.bottom);
            } else {
                view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });
        setContentView(root);
        root.postDelayed(this::hideSplash, 5000);  // на случай, если страница так и не ответит
        connect(false);
    }

    /** Значок и название плавно появляются, а когда страница готова — исчезают. */
    private LinearLayout splashScreen() {
        float dp = getResources().getDisplayMetrics().density;
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(Color.BLACK);
        box.setClickable(true);
        ImageView logo = new ImageView(this);
        logo.setImageResource(getResources().getIdentifier("icon", "drawable", getPackageName()));
        box.addView(logo, new LinearLayout.LayoutParams((int) (88 * dp), (int) (88 * dp)));
        TextView name = new TextView(this);
        name.setText("Streamix");
        name.setTextColor(Color.WHITE);
        name.setTextSize(26);
        name.setLetterSpacing(0.08f);
        name.setPadding(0, (int) (16 * dp), 0, 0);
        box.addView(name, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        logo.setAlpha(0f);
        logo.setScaleX(0.85f);
        logo.setScaleY(0.85f);
        logo.animate().alpha(1f).scaleX(1f).scaleY(1f).setDuration(500).start();
        name.setAlpha(0f);
        name.setTranslationY(12 * dp);
        name.animate().alpha(1f).translationY(0).setStartDelay(250).setDuration(500).start();
        started = SystemClock.uptimeMillis();
        return box;
    }

    private void hideSplash() {
        long wait = Math.max(0, started + 1300 - SystemClock.uptimeMillis());
        splash.postDelayed(() -> splash.animate().alpha(0f).setDuration(450)
                .withEndAction(() -> splash.setVisibility(View.GONE)).start(), wait);
    }

    /** Полосы вокруг страницы и значки на них — под тему, выбранную на странице. */
    @SuppressWarnings("deprecation")
    private void paint(String theme) {
        boolean light = "mono".equals(theme);
        int color = light ? Color.WHITE : Color.BLACK;
        root.setBackgroundColor(color);
        web.setBackgroundColor(color);
        getWindow().setStatusBarColor(color);
        getWindow().setNavigationBarColor(color);
        View decor = getWindow().getDecorView();
        decor.setSystemUiVisibility(light ? View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
                | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR : 0);
    }

    /** Кнопки локального экрана и смена темы приходят адресами streamix://. */
    private void command(String name, String value) {
        if ("theme".equals(name) && value != null) {
            prefs.edit().putString("theme", value).apply();
            paint(value);
        } else if ("retry".equals(name)) {
            connect(false);
        } else if ("open".equals(name) && value != null) {
            String typed = value.trim().replaceFirst("^http://", "").replaceFirst("/.*$", "");
            if (!typed.isEmpty()) {
                open(typed, false);
            }
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == PICK_IMAGE && picking != null) {
            picking.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            picking = null;
        }
    }

    private String saved() {
        return prefs.getString("host", "");
    }

    private void showLocal(String state) {
        loaded = false;
        web.loadUrl("file:///android_asset/offline.html#" + state + "/"
                + prefs.getString("theme", "classic"));
    }

    private void open(String host, boolean moveKey) {
        String old = saved();
        String token = token(old);
        if (moveKey && token != null && !host.equals(old)) {
            setCookie(host, token, 31536000);
        } else if (!moveKey && token(host) != null) {
            setCookie(host, "", 0);  // не доказал, что знает ключ, — ключа он и не получит
        }
        prefs.edit().putString("host", host).apply();
        loaded = true;
        web.loadUrl("http://" + host + "/");
    }

    private static void setCookie(String host, String value, int seconds) {
        CookieManager.getInstance().setCookie("http://" + host + "/", COOKIE + "=" + value
                + "; Max-Age=" + seconds + "; Path=/; HttpOnly; SameSite=Strict");
    }

    private String token(String host) {
        if (host.isEmpty()) {
            return null;
        }
        String cookies = CookieManager.getInstance().getCookie("http://" + host + "/");
        if (cookies == null) {
            return null;
        }
        for (String part : cookies.split(";")) {
            String[] pair = part.trim().split("=", 2);
            if (pair.length == 2 && pair[0].equals(COOKIE)) {
                return pair[1];
            }
        }
        return null;
    }

    private void searchLater() {
        web.removeCallbacks(retry);
        if (active) {
            web.postDelayed(retry, RETRY_MS);
        }
    }

    /**
     * Ищет компьютер в фоне: сначала прежний адрес, потом все, кто ответил в сети.
     * quiet — повторный поиск: экран не меняется, набранный вручную адрес не стирается.
     */
    private void connect(boolean quiet) {
        if (!loaded && !quiet) {
            showLocal("searching");
        }
        if (searching) {
            return;
        }
        searching = true;
        String old = saved();
        String token = token(old);
        new Thread(() -> {
            Set<String> found = new LinkedHashSet<>();
            if (!old.isEmpty()) {
                found.add(old);
            }
            // Прежний адрес подошёл — сеть можно не опрашивать.
            String chosen = !old.isEmpty() && token != null && knows(old, token) ? old : null;
            if (chosen == null) {
                found.addAll(discover());
                if (token != null) {
                    for (String host : found) {
                        if (knows(host, token)) {
                            chosen = host;
                            break;
                        }
                    }
                }
            }
            boolean proven = chosen != null;
            if (chosen == null) {
                // Ключ не переносится: компьютер попросит код заново.
                for (String host : found) {
                    if (ask(host, "0") != null) {
                        chosen = host;
                        break;
                    }
                }
            }
            String host = chosen;
            runOnUiThread(() -> {
                searching = false;
                if (host == null) {
                    // поверх «ищу…» или пропавшей страницы; уже открытый экран не трогаем
                    String shown = web.getUrl();
                    if (shown == null || !shown.contains("offline.html#missing")) {
                        showLocal("missing");
                    }
                    searchLater();
                } else if (!loaded || (proven && !host.equals(saved()))) {
                    open(host, proven);
                }
            });
        }).start();
    }

    private static Set<String> discover() {
        Set<String> found = new LinkedHashSet<>();
        try (DatagramSocket socket = new DatagramSocket()) {
            socket.setBroadcast(true);
            socket.setSoTimeout(400);
            byte[] question = "STREAMIX?".getBytes(StandardCharsets.US_ASCII);
            Set<InetAddress> targets = new LinkedHashSet<>();
            targets.add(InetAddress.getByName("255.255.255.255"));
            for (NetworkInterface net : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                for (InterfaceAddress item : net.getInterfaceAddresses()) {
                    if (item.getBroadcast() != null) {
                        targets.add(item.getBroadcast());
                    }
                }
            }
            for (int attempt = 0; attempt < 3 && found.isEmpty(); attempt++) {
                for (InetAddress target : targets) {
                    try {
                        socket.send(new DatagramPacket(question, question.length, target,
                                DISCOVERY_PORT));
                    } catch (IOException ignored) {
                        // этот адаптер не умеет рассылку — спросим остальные
                    }
                }
                try {
                    while (true) {
                        DatagramPacket answer = new DatagramPacket(new byte[64], 64);
                        socket.receive(answer);
                        String[] words = new String(answer.getData(), 0, answer.getLength(),
                                StandardCharsets.US_ASCII).split(" ");
                        if (words.length == 2 && words[0].equals("STREAMIX")
                                && words[1].matches("\\d{1,5}")) {
                            found.add(answer.getAddress().getHostAddress() + ":" + words[1]);
                        }
                    }
                } catch (SocketTimeoutException done) {
                    // ответы за этот заход собраны
                }
            }
        } catch (IOException ignored) {
            // нет сети: покажем экран «не найден»
        }
        return found;
    }

    /** Ответ компьютера на проверку или null, если по адресу его нет. */
    private static JSONArray ask(String host, String nonce) {
        try {
            HttpURLConnection link = (HttpURLConnection)
                    new URL("http://" + host + "/api/hello?nonce=" + nonce).openConnection();
            link.setConnectTimeout(2000);
            link.setReadTimeout(3000);
            try (InputStream input = link.getInputStream()) {
                ByteArrayOutputStream body = new ByteArrayOutputStream();
                byte[] chunk = new byte[4096];
                for (int read; (read = input.read(chunk)) > 0 && body.size() < 65536; ) {
                    body.write(chunk, 0, read);
                }
                return new JSONObject(body.toString("UTF-8")).getJSONArray("proofs");
            } finally {
                link.disconnect();
            }
        } catch (Exception unreachable) {
            return null;
        }
    }

    /** Знает ли компьютер по этому адресу наш ключ. Сам ключ при этом не передаётся. */
    private static boolean knows(String host, String token) {
        byte[] random = new byte[16];
        new SecureRandom().nextBytes(random);
        String nonce = hex(random);
        JSONArray proofs = ask(host, nonce);
        if (proofs == null) {
            return false;
        }
        try {
            String key = hex(MessageDigest.getInstance("SHA-256")
                    .digest(token.getBytes(StandardCharsets.UTF_8)));
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key.getBytes(StandardCharsets.US_ASCII), "HmacSHA256"));
            String expected = hex(mac.doFinal(nonce.getBytes(StandardCharsets.UTF_8)));
            for (int i = 0; i < proofs.length(); i++) {
                if (expected.equals(proofs.optString(i))) {
                    return true;
                }
            }
        } catch (GeneralSecurityException impossible) {
            return false;
        }
        return false;
    }

    private static String hex(byte[] data) {
        StringBuilder text = new StringBuilder();
        for (byte value : data) {
            text.append(String.format("%02x", value & 0xff));
        }
        return text.toString();
    }

    @Override
    protected void onResume() {
        super.onResume();
        active = true;
        // Пока приложение было свёрнуто, компьютер могли запустить или сменить ему адрес.
        connect(true);
    }

    @Override
    protected void onPause() {
        active = false;
        web.removeCallbacks(retry);
        CookieManager.getInstance().flush();
        web.evaluateJavascript("document.querySelector('video')?.pause()", null);
        super.onPause();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (!loaded) {
            super.onBackPressed();
            return;
        }
        web.evaluateJavascript("window.goBack ? goBack() : false", handled -> {
            if (!"true".equals(handled)) {
                finish();
            }
        });
    }
}
