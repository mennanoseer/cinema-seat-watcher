# Seat watcher

Checks a booking page every 30 minutes (GitHub Actions) for free seats in chosen
rows/showtimes and sends an email when one frees up or a new showtime appears.

Settings are in `config.json`. The page address and email credentials are GitHub
secrets, never in the repo.
