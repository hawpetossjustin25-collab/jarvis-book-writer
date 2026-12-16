"""AceBot Films inside Jarvis: movies and TV series made as Godot 4.8 projects (one scene per shot) and rendered to
video with Godot's movie recorder. Zubzero works on them in the five film slots; assets come from the shared asset
repository and factory."""
from jarvis_books.films.project import FILM_FILE, FORMS, FilmError, create_film, read_film, shots
from jarvis_books.films.render import assemble, render_film, render_shot

__all__ = ["FILM_FILE", "FORMS", "FilmError", "create_film", "read_film", "shots", "assemble", "render_film",
           "render_shot"]
