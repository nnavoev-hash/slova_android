[app]

# Название и идентификатор приложения
title = Слова
package.name = slova
package.domain = org.slova

# Исходники
source.dir = .
source.include_exts = py,png,jpg,kv,atlas
version = 1.0

# Зависимости (Kivy)
requirements = python3,kivy

# Настройки приложения
orientation = portrait
fullscreen = 0

# Иконка и заставка
icon.filename = %(source.dir)s/data/icon.png
presplash.color = #141721

# --- Android ---
android.api = 33
android.minapi = 21
android.ndk_api = 21
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
android.allow_backup = True

# Разрешения: классический Bluetooth (SPP/RFCOMM) + разрешения Android 12+
android.permissions = BLUETOOTH, BLUETOOTH_ADMIN, BLUETOOTH_SCAN, BLUETOOTH_CONNECT, ACCESS_FINE_LOCATION

# Логи
android.logcat_filters = *:S python:D

[buildozer]
log_level = 2
warn_on_root = 1
