from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from getpass import getpass
from urllib.parse import quote

import requests
from tqdm import tqdm


# Объявляю класс для хранения информации о загруженном файле (имя, путь, размер)
@dataclass
class BackupReport:
    file_name: str
    disk_path: str
    size: int

# Объявляю класс по взаимодействию с CATAAS
class CatImageService:
    """Класс для формирования URL-адресов с CATAAS."""

    # Базовый адрес API (взят из постановки задачи)
    API_ENDPOINT = "https://cataas.com"

    # Объявляю @classmethod, который позволяет вызывать метод без создания экземпляра класса
    @classmethod
    def build_request_data(cls, caption: str) -> tuple[str, str]:
        safe_url_text = quote(caption, safe="")
        url = f"{cls.API_ENDPOINT}/cat/says/{safe_url_text}"

        # Обязательно удаляю символы, которые запрещены в названии файлов
        sanitized = re.sub(r'[\\/*?:"<>|]', "", caption).strip()
        # Заменяю все пробелы на нижнее подчеркивание, а также если строка осталась пустой - то завожу имя "base_cat"
        file_stem = re.sub(r"\s+", "_", sanitized) or "base_cat"
        return url, f"{file_stem}.jpg"


# Класс-клиент для работы с REST API Яндекс.Диска
class YaDiskUploader:
    """Клиент для работы с REST API Яндекс.Диска."""

    BASE_URL = "https://cloud-api.yandex.net"

    # Вызывается при создании объекта YaDiskUploader
    def __init__(self, oauth_token: str, target_folder: str):
        self.target_folder = target_folder
        self.session = requests.Session()
        auth_value = oauth_token if oauth_token.startswith("OAuth ") else f"OAuth {oauth_token}"
        self.session.headers.update({"Authorization": auth_value})

    # Метод для создания папки на Яндекс.Диске
    def ensure_directory(self) -> bool:
        response = self.session.put(
            f"{self.BASE_URL}/v1/disk/resources",
            params={"path": self.target_folder},
        )
        if response.status_code not in (201, 409):
            print(f"Ответ Диска: {response.status_code} {response.text}")
        return response.status_code in (201, 409)

    # Метод для загрузки файла на Яндекс.Диск "по воздуху"
    def upload_from_url(self, source_url: str, remote_filename: str) -> BackupReport | None:
        destination = f"{self.target_folder}/{remote_filename}"
        upload_resp = self.session.post(
            f"{self.BASE_URL}/v1/disk/resources/upload",
            params={"url": source_url, "path": destination, "overwrite": "true"},
        )
        # 201 — файл скачан мгновенно, 202 — задача принята и выполняется
        if upload_resp.status_code not in (201, 202):
            print(f"Ошибка запуска загрузки: {upload_resp.status_code}")
            return None

        if upload_resp.status_code == 202:
            try:
                status_link = upload_resp.json().get("href")
            except ValueError:
                status_link = None
            if not status_link or not self._poll_operation(status_link):
                return None

        return self._fetch_metadata(destination)


    # Метод для ожидания завершения загрузки файла серверами Яндекса
    def _poll_operation(self, status_link: str) -> bool:
        # Делаю до 30 попыток проверки статуса с интервалом в 2 секунды
        for _ in range(30):
            try:
                check = self.session.get(status_link)
            except requests.RequestException:
                return False
            if check.status_code == 200:
                state = check.json().get("status")
                if state == "success":
                    return True
                if state == "failed":
                    return False
            # Жду 2 секунды перед следующей проверкой (возможно, стоит больше, но, кажется, что это позволит не перегрузить API запросами)
            time.sleep(2)
        return False

    # Метод для получения информации о загруженном файле 
    def _fetch_metadata(self, remote_path: str) -> BackupReport | None:
        try:
            meta_resp = self.session.get(
                f"{self.BASE_URL}/v1/disk/resources",
                params={"path": remote_path, "fields": "name,path,size"},
            )
        except requests.RequestException:
            return None
        # Защита от ошибки - если файл не найден или произошла другая ошибка, возвращаем None
        if meta_resp.status_code != 200:
            return None

        # Преобразую ответ сервера из JSON в словарь Python
        payload = meta_resp.json()
        return BackupReport(
            file_name=payload.get("name", ""),
            disk_path=payload.get("path", ""),
            size=payload.get("size", 0)
        )


# Функция для сохранения списка отчетов о загрузке в локальный JSON-файл
def export_report(records: list[BackupReport], output_path: str = "backup_log.json") -> None:
    # Читаем существующий журнал, если он есть, чтобы не терять прошлые записи
    existing: list[dict] = []
    if os.path.exists(output_path):
        try:
            with open(output_path, "r", encoding="utf-8") as file_obj:
                existing = json.load(file_obj)
        except (json.JSONDecodeError, OSError):
            existing = []
            
    if not isinstance(existing, list):
        existing = []

    existing.extend(
        {"file_name": item.file_name, "path": item.disk_path, "size": item.size}
        for item in records
    )
    with open(output_path, "w", encoding="utf-8") as file_obj:
        json.dump(existing, file_obj, ensure_ascii=False, indent=4)

# Главная функция
def run_backup() -> None:
    group_title = "AIEPYAPI-162"
    user_caption = input("Введите текст для нанесения на картинку: ").strip()
    if not user_caption:
        print("Ошибка: текст не может быть пустым.")
        return

    # Токен читаю скрыто или из переменной окружения
    token = os.getenv("YANDEX_OAUTH_TOKEN") or getpass("Введите OAuth-токен Яндекс.Диска: ")
    if not token:
        print("Ошибка: токен не указан.")
        return

    uploader = YaDiskUploader(oauth_token=token, target_folder=group_title)

    try:
        with tqdm(total=3, desc="Резервное копирование", unit="шаг") as progress:
            if not uploader.ensure_directory():
                progress.close()
                print("\nНе удалось создать папку на Диске. Проверьте токен.")
                return
            progress.update(1)

            cat_url, filename = CatImageService.build_request_data(user_caption)
            report = uploader.upload_from_url(source_url=cat_url, remote_filename=filename)
            progress.update(1)

            if report:
                export_report([report])
                progress.update(1)
                print(f"\nУспешно! Файл '{report.file_name}' загружен, отчет записан в backup_log.json.")
            else:
                progress.close()
                print("\nНе удалось завершить загрузку изображения.")
    except requests.RequestException as error:
        print(f"\nПроблема с сетью или API: {error}")


if __name__ == "__main__":
    run_backup()
