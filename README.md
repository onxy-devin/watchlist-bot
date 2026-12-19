# Watchlist-Bot

Schickt per Telegram neue Nachrichten zu 23 Werten (etwa alle 20 Minuten) und jeden Morgen eine Übersicht mit Kurs in Euro und Analysten-Meinung.

- Werte ändern: `watchlist.json` bearbeiten (Name, Yahoo-Kürzel, Suchbegriff für News).
- Läuft über GitHub Actions. Token und Chat-ID liegen als GitHub Secrets, nie im Code.
- Keine Anlageberatung.
