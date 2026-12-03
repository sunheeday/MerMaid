package com.mermaid.passenger.ui

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.companion.AssociationInfo
import android.companion.AssociationRequest
import android.companion.BluetoothLeDeviceFilter
import android.companion.CompanionDeviceManager
import android.content.Context
import android.content.Intent
import android.content.IntentSender
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.ParcelUuid
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.ActivityResult
import androidx.activity.result.IntentSenderRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.dp
import androidx.core.content.IntentCompat
import com.mermaid.passenger.data.Cmd
import com.mermaid.passenger.data.Prefs
import com.mermaid.passenger.data.Repo
import com.mermaid.passenger.protocol.Proto
import com.mermaid.passenger.service.GpsFeed
import com.mermaid.passenger.service.LinkService
import com.mermaid.passenger.service.Presence
import java.util.regex.Pattern

/** 화면 ID (화면정의서 1장) */
enum class Screen { WELCOME, PERMS, REGISTER, PROFILE_ONB, HOME, REGISTER_AGAIN, PROFILE, SETTINGS, DIAG, DASH }

class MainActivity : ComponentActivity() {
    /** 화면이 다시 보일 때마다 증가 → 권한 상태 다시 읽기 */
    private val resumeTick = mutableIntStateOf(0)
    private var assocDone: ((String?, String?) -> Unit)? = null
    private val assocLauncher = registerForActivityResult(ActivityResultContracts.StartIntentSenderForResult()) { onAssocResult(it) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { MerMaidTheme { AppRoot(this, resumeTick.intValue) } }
    }

    override fun onResume() {
        super.onResume()
        resumeTick.intValue++
        connectIfReady()
        Repo.send(Cmd.RefreshScreen) // 오버레이 권한이 바뀌었을 수 있음
    }

    /** 앱을 열면 즉시 연결 (APP-F-03). 이미 연결돼 있으면 서비스가 무시 */
    fun connectIfReady() {
        val s = Prefs.settings.value
        if (s.onboarded && s.registered && Perms.bt(this)) LinkService.start(this)
    }

    fun finishOnboarding() {
        Prefs.edit { putBoolean(Prefs.K_ONB, true) }
        connectIfReady()
    }

    // ───────── 차량 등록 (APP-03, CompanionDeviceManager)
    fun registerBridge(done: (address: String?, error: String?) -> Unit) {
        assocDone = done
        val cdm = getSystemService(CompanionDeviceManager::class.java)
        // 광고 패킷에 이름과 128비트 UUID가 다 안 들어갈 수 있어 두 조건 중 하나만 맞아도 표시
        val byName = BluetoothLeDeviceFilter.Builder()
            // 이미 본딩된 폰은 광고 이름(MSAgent-xxxx) 대신 저장된 GAP 이름(MSAgent)으로 보인다 → 둘 다 받는다
            .setNamePattern(Pattern.compile(Pattern.quote(Proto.NAME_PREFIX.trimEnd('-')) + "(-.*)?")).build()
        val byService = BluetoothLeDeviceFilter.Builder()
            .setScanFilter(ScanFilter.Builder().setServiceUuid(ParcelUuid(Proto.SERVICE)).build()).build()
        val req = AssociationRequest.Builder().addDeviceFilter(byName).addDeviceFilter(byService).setSingleDevice(false).build()
        cdm.associate(req, object : CompanionDeviceManager.Callback() {
            // Android 13+의 onAssociationPending 기본 구현이 이 함수를 부름
            @Deprecated("Android 12 호환")
            override fun onDeviceFound(intentSender: IntentSender) {
                assocLauncher.launch(IntentSenderRequest.Builder(intentSender).build())
            }

            override fun onFailure(error: CharSequence?) {
                assocDone?.invoke(null, error?.toString() ?: "차를 찾지 못했어요"); assocDone = null
            }
        }, null)
    }

    @SuppressLint("MissingPermission")
    @Suppress("DEPRECATION")
    private fun onAssocResult(r: ActivityResult) {
        val done = assocDone; assocDone = null
        val data = r.data
        if (r.resultCode != RESULT_OK || data == null) { done?.invoke(null, null); return }
        val scan = IntentCompat.getParcelableExtra(data, CompanionDeviceManager.EXTRA_DEVICE, ScanResult::class.java)
        var address = scan?.device?.address
            ?: IntentCompat.getParcelableExtra(data, CompanionDeviceManager.EXTRA_DEVICE, BluetoothDevice::class.java)?.address
        if (address == null && Build.VERSION.SDK_INT >= 33) {
            address = IntentCompat.getParcelableExtra(data, CompanionDeviceManager.EXTRA_ASSOCIATION, AssociationInfo::class.java)
                ?.deviceMacAddress?.toString()?.uppercase()
        }
        if (address == null) { done?.invoke(null, "기기 정보를 받지 못했어요"); return }
        val name = scan?.scanRecord?.deviceName
            ?: (if (Perms.bt(this)) scan?.device?.name else null)
            ?: address
        Prefs.setBridge(address, name)
        Presence.observe(this, address)
        Repo.log('·', "차량 등록: $name")
        done?.invoke(address, null)
    }

    /** 등록 해제 (APP-06): 존재 감시 중지 → CDM 연결 해제 → 서비스 종료 */
    @Suppress("DEPRECATION")
    fun unregisterBridge() {
        val addr = Prefs.settings.value.bridgeAddress ?: return
        Presence.stop(this, addr)
        val cdm = getSystemService(CompanionDeviceManager::class.java)
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                cdm.myAssociations.filter { it.deviceMacAddress?.toString().equals(addr, ignoreCase = true) }
                    .forEach { cdm.disassociate(it.id) }
            } else cdm.disassociate(addr)
        } catch (_: Exception) {}
        LinkService.sendIfRunning(this, LinkService.ACTION_STOP)
        Prefs.setBridge(null, null)
    }

    fun openOverlaySettings() = safeStart(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))

    @SuppressLint("BatteryLife") // 데모용 사이드로드 배포 가정 (요구사항정의서 7장)
    fun openBatterySettings() = safeStart(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))

    fun openAppSettings() = safeStart(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))

    private fun safeStart(i: Intent) { try { startActivity(i) } catch (_: Exception) { openAppSettingsFallback() } }
    private fun openAppSettingsFallback() { try { startActivity(Intent(Settings.ACTION_SETTINGS)) } catch (_: Exception) {} }
}

/** 권한 상태 (APP-F-40) */
object Perms {
    val BT = arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)
    private fun granted(c: Context, p: String) = c.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED
    fun bt(c: Context) = BT.all { granted(c, it) }
    fun notif(c: Context) = Build.VERSION.SDK_INT < 33 || granted(c, Manifest.permission.POST_NOTIFICATIONS)
    fun overlay(c: Context) = Settings.canDrawOverlays(c)
    fun battery(c: Context) = c.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(c.packageName)
    /** 차 속도(GPS). 정확한 위치여야 GPS 속도가 나온다 */
    val LOC = arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
    fun loc(c: Context) = GpsFeed.fine(c)
    fun missing(c: Context) = listOf(bt(c), notif(c), overlay(c), battery(c), loc(c)).count { !it }
}

/** 하단 탭 바로 오가는 네 화면 (순서 = 탭 순서) */
private enum class Tab(val screen: Screen, val label: String, val icon: ImageVector) {
    HOME(Screen.HOME, "홈", Icons.Filled.Home),
    DASH(Screen.DASH, "대시보드", Icons.AutoMirrored.Filled.List),
    DIAG(Screen.DIAG, "RF 진단", Icons.Filled.Build),
    SETTINGS(Screen.SETTINGS, "설정", Icons.Filled.Settings),
}

@Composable
fun AppRoot(act: MainActivity, tick: Int) {
    val settings by Prefs.settings.collectAsState()
    var screen by rememberSaveable { mutableStateOf(if (settings.onboarded) Screen.HOME else Screen.WELCOME) }
    // 프로필·차 등록 같은 하위 화면을 닫으면 들어오기 전 탭으로 돌아간다
    var lastTab by rememberSaveable { mutableStateOf(Screen.HOME) }
    val tab = Tab.entries.firstOrNull { it.screen == screen }
    val go: (Screen) -> Unit = { next -> if (tab != null) lastTab = screen; screen = next }
    val sub = screen in setOf(Screen.PROFILE, Screen.REGISTER_AGAIN)
    // 뒤로: 하위 화면 → 들어온 탭, 홈이 아닌 탭 → 홈, 홈 → 앱 닫기(시스템 기본)
    BackHandler(enabled = sub || (tab != null && tab != Tab.HOME)) { screen = if (sub) lastTab else Screen.HOME }

    Surface(color = MaterialTheme.colorScheme.background, modifier = Modifier.fillMaxSize()) {
        if (tab != null) {
            Scaffold(
                containerColor = MaterialTheme.colorScheme.background,
                contentWindowInsets = WindowInsets.safeDrawing,
                bottomBar = { BottomTabs(tab) { screen = it.screen } },
            ) { pad ->
                // 태블릿·가로 화면에서 글줄이 너무 길어지지 않게 가운데에 폭을 제한
                Box(Modifier.fillMaxSize().padding(pad).consumeWindowInsets(pad), contentAlignment = Alignment.TopCenter) {
                    Box(Modifier.fillMaxHeight().widthIn(max = 720.dp)) {
                        when (tab) {
                            Tab.HOME -> HomeScreen(act, tick, go)
                            Tab.DASH -> DashboardScreen(go)
                            Tab.DIAG -> DiagnosticsScreen()
                            Tab.SETTINGS -> SettingsScreen(act, tick, go)
                        }
                    }
                }
            }
        } else Box(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
            when (screen) {
                Screen.WELCOME -> WelcomeScreen { screen = Screen.PERMS }
                Screen.PERMS -> PermissionsScreen(act, tick) { screen = Screen.REGISTER }
                Screen.REGISTER -> RegisterScreen(act, onboarding = true, onDone = { screen = Screen.PROFILE_ONB })
                Screen.REGISTER_AGAIN -> RegisterScreen(act, onboarding = false, onDone = { act.connectIfReady(); screen = lastTab })
                Screen.PROFILE_ONB -> ProfileScreen(onboarding = true, onBack = null) { act.finishOnboarding(); screen = Screen.HOME }
                Screen.PROFILE -> ProfileScreen(onboarding = false, onBack = { screen = lastTab }) { screen = lastTab }
                else -> Unit // 탭 화면은 위에서 그린다
            }
        }
    }
}

/**
 * 화면 아래에 붙는 탭 바. 기본 NavigationBar(80dp)보다 얇게: 바 56dp, 아이콘 20dp, 이름 10.5sp.
 * 고른 탭은 브랜드 색 + 아이콘 뒤 작은 알약. 위쪽은 얇은 선 하나로만 나눈다.
 * 분할 화면처럼 높이가 낮으면 44dp로 줄이고 아이콘만 보인다 (이름은 contentDescription으로 읽힌다).
 */
@Composable
private fun BottomTabs(current: Tab, onPick: (Tab) -> Unit) {
    val compact = LocalConfiguration.current.screenHeightDp < 480
    val accent = MaterialTheme.colorScheme.primary
    val idle = MaterialTheme.colorScheme.onSurfaceVariant
    Column(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).windowInsetsPadding(WindowInsets.navigationBars)) {
        HorizontalDivider(thickness = 0.5.dp, color = MaterialTheme.colorScheme.outline.copy(alpha = 0.6f))
        Row(Modifier.fillMaxWidth().height(if (compact) 44.dp else 56.dp).selectableGroup()) {
            Tab.entries.forEach { t ->
                val sel = t == current
                val tint by animateColorAsState(if (sel) accent else idle, label = "tabTint")
                Column(
                    Modifier.weight(1f).fillMaxHeight()
                        .selectable(selected = sel, role = Role.Tab, onClick = { if (!sel) onPick(t) }),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    Box(
                        Modifier.size(width = 44.dp, height = 26.dp).clip(RoundedCornerShape(13.dp))
                            .background(if (sel) accent.copy(alpha = 0.12f) else Color.Transparent),
                        contentAlignment = Alignment.Center,
                    ) { Icon(t.icon, contentDescription = t.label, tint = tint, modifier = Modifier.size(20.dp)) }
                    if (!compact) {
                        Spacer(Modifier.height(2.dp))
                        Text(t.label, color = tint, fontSize = 10.5.sp, lineHeight = 12.sp,
                            fontWeight = if (sel) FontWeight.Bold else FontWeight.Medium, maxLines = 1)
                    }
                }
            }
        }
    }
}
