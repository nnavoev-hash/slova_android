# Игра «Слова» — Android APK

Kivy-приложение: игра в слова для компании. Два режима:

- **Один смартфон** — все играют на одном устройстве (2–8 игроков, 2 команды, 3 раунда).
- **Bluetooth** — один телефон ведущий (сервер), остальные подключаются как игроки.
  Минимум 2 устройства. Ведущий показывает свой MAC-адрес на экране, игроки вводят его
  и вводят имя + 5 слов. Ведущий нажимает «Начать игру»; слово видно только тому,
  чей сейчас ход.

## Сборка APK

Buildozer работает только на Linux, поэтому на Windows APK собирают одним из способов.

### Способ 1. GitHub Actions (проще всего, ничего не устанавливать)

1. Создайте пустой репозиторий на github.com (можно приватный).
2. В этой папке выполните:
   ```
   git init
   git add .
   git commit -m "Игра Слова"
   git branch -M main
   git remote add origin https://github.com/ВАШ_ЛОГИН/slova_android.git
   git push -u origin main
   ```
   (при запросе пароля — Personal Access Token или вход через Git Credential Manager).
3. Откройте репозиторий → вкладка **Actions** → сборка «Build Android APK» запустится сама
   (или нажмите **Run workflow**). Первая сборка ~15–25 минут.
4. Когда сборка позеленеет, откройте её → внизу раздел **Artifacts** → скачайте
   `slova-android-apk` (внутри `slova-1.0-…-debug.apk`).
5. Перекиньте APK на телефон и установите (разрешите установку из неизвестных источников).

### Способ 2. WSL2 (сборка на этом ПК)

1. Установите WSL2 с Ubuntu (PowerShell от администратора, затем перезагрузка):
   ```
   wsl --install -d Ubuntu
   ```
2. В Ubuntu выполните:
   ```
   sudo apt update && sudo apt install -y git zip unzip openjdk-17-jdk python3-pip \
        autoconf libtool pkg-config zlib1g-dev libncurses5-dev libncursesw5-dev \
        cmake libffi-dev libssl-dev
   pip3 install --user buildozer cython
   ```
3. Скопируйте проект в Linux-файловую систему (не в `/mnt/c`) и соберите:
   ```
   cp -r /mnt/c/Users/user/Desktop/slova_android ~/slova_android
   cd ~/slova_android
   ~/.local/bin/buildozer android debug
   ```
   Готовый APK — в `bin/`. Первая сборка скачает Android SDK/NDK (~5 ГБ, 30–60 минут).

### Способ 3. Google Colab

Загрузите папку проекта в Colab и выполните те же команды, что для Ubuntu
(`apt-get install ...`, `pip install buildozer`, `buildozer android debug`), затем скачайте
`bin/*.apk`. В бесплатном Colab может не хватить времени на первую сборку.

## Проверка на телефонах (Bluetooth)

1. На обоих телефонах: **Настройки → Bluetooth → Включить**.
2. Телефон ведущего: «Bluetooth (ведущий)» → разрешить доступ к устройствам рядом
   (Android 12+) → на экране появится «MAC ведущего: XX:XX:…».
3. Телефоны игроков: «Bluetooth (игрок)» → ввести MAC ведущего → «Подключиться» →
   имя и 5 слов → «Отправить».
4. На телефоне ведущего появится список подключённых игроков; «Начать игру» станет
   активной после 2 игроков.
5. Сопряжение в настройках Android не требуется (используется insecure RFCOMM).
   Если подключение не идёт — попробуйте сопрячь телефоны в настройках и повторить.

## Файлы

- `main.py` — вся игра (копия `C:\Users\user\Desktop\игра слова.py`).
- `buildozer.spec` — конфигурация сборки (разрешения Bluetooth, API 33, minSdk 21).
- `data/icon.png` — иконка.
- `.github/workflows/build.yml` — автосборка APK в GitHub Actions.
