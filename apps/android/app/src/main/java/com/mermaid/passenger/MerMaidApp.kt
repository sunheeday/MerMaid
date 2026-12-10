package com.mermaid.passenger

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import com.mermaid.passenger.data.Prefs

class MerMaidApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Prefs.init(this)
        // 상주 알림 채널: 중요도 낮음 = 헤드업·소리·진동 없음 (APP-F-24)
        val ch = NotificationChannel(CHANNEL_LINK, getString(R.string.channel_link), NotificationManager.IMPORTANCE_LOW).apply {
            description = getString(R.string.channel_link_desc)
            setShowBadge(false)
        }
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(ch)
        // 예전 버전의 "멀미 정도 묻기" 채널이 남아 있으면 지운다 (멀미 점수 입력 제거)
        nm.deleteNotificationChannel(OLD_CHANNEL_SYM)
    }

    companion object {
        const val CHANNEL_LINK = "link"
        private const val OLD_CHANNEL_SYM = "sym"
    }
}
