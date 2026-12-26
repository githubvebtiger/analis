# Analis — Production Deployment (systemd + gunicorn + nginx)

Архив распаковать в `/root/analis`. Базу (`data/analis.db`) и `.env` архив
не содержит — существующие на сервере не затираются.

## 1. На VDS (один раз)

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip nginx

cd /root
tar -xzf analis_2026-08-27.tar.gz
cd /root/analis

python3 -m venv venv
source venv/bin/activate
pip install -U pip
pip install -r requirements.txt

mkdir -p data logs reports

cp .env.example .env
# Обязательно: длинный SECRET_KEY. Дефолтного admin/admin123 больше нет.
python3 -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48))"
# вставьте ключ в .env
# Первый запуск откроет /setup — создайте администратора.
# Для HTTPS: COOKIE_SECURE=1
```

## 2. Systemd

```bash
cp /root/analis/deploy/analis.service /etc/systemd/system/analis.service
systemctl daemon-reload
systemctl enable --now analis
systemctl status analis
```

## 3. Nginx

```bash
cp /root/analis/deploy/nginx.conf /etc/nginx/sites-available/analis
ln -sf /etc/nginx/sites-available/analis /etc/nginx/sites-enabled/analis
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx
```

## 4. Логи

```bash
journalctl -u analis -f
journalctl -u analis --since "10 min ago" -n 100
```

## 5. Обновление кода

Распаковать архив поверх `/root/analis` (`.env` и `data/` не входят в архив),
затем:

```bash
cd /root/analis
source venv/bin/activate
pip install -r requirements.txt
systemctl restart analis
```
