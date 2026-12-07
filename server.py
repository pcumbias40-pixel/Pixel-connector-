"""Servidor MCP de pixel art.

Permite a Claude crear lienzos pequeños, dibujar píxel por píxel (o con
filas de texto + paleta), y exportar el resultado como imagen PNG.
"""
import base64
import colorsys
import functools
import hmac
import inspect
import io
import ipaddress
import math
import os
import random
import socket
import unicodedata
import urllib.parse
import urllib.request

from PIL import Image as PILImage
from PIL import ImageColor

try:  # mcp 2.x
    from mcp.server.mcpserver import Image, MCPServer

    mcp = MCPServer("pixel-art")
    RUN_KWARGS = {"host": "0.0.0.0", "port": 8000}
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image

    mcp = FastMCP("pixel-art", host="0.0.0.0", port=8000)
    RUN_KWARGS = {}

MAX_SIZE = 2000
canvases: dict = {}
layer_groups: dict = {}  # grupo -> lista de capas, de abajo hacia arriba: {"name","visible","opacity"}
histories: dict = {}  # name -> {"undo": [...], "redo": [...]}
SAVE_DIR = os.environ.get("PIXEL_SAVE_DIR", "saves")

# Herramientas que modifican un lienzo: antes de ejecutarse se guarda una copia para poder deshacer.
# El valor indica qué parámetro (o parámetros, el primero que tenga valor) dice cuál lienzo cambia.
MUTATING = {
    "new_canvas": ("name",), "set_pixels": ("name",), "draw_rows": ("name",), "fill_rect": ("name",),
    "draw_line": ("name",), "flood_fill": ("name",), "adjust_canvas": ("name",), "apply_light": ("name",),
    "draw_circle": ("name",), "draw_ellipse": ("name",), "stroke_rect": ("name",), "draw_polygon": ("name",),
    "gradient_fill": ("name",), "replace_color": ("name",), "outline_sprite": ("name",),
    "flip_canvas": ("name",), "add_light": ("name",), "add_lights": ("name",), "auto_light": ("name",), "ambient_light": ("name",), "cast_shadow": ("name",), "fill_texture": ("name",), "tint_canvas": ("name",), "rotate_canvas": ("name",), "import_image": ("name",),
    "enhance_canvas": ("output", "name"), "reduce_palette": ("output", "name"),
    "duplicate_canvas": ("new_name",), "paste_canvas": ("target",), "load_canvas": ("name",),
}


def _snapshot_of(canvas):
    if canvas is None:
        return None
    return {"w": canvas["w"], "h": canvas["h"], "px": [row[:] for row in canvas["px"]]}


def _push_history(target):
    h = histories.setdefault(target, {"undo": [], "redo": []})
    if target not in canvases:  # lienzo nuevo: no hay estado anterior al que volver
        h["undo"].clear()
        h["redo"].clear()
        return h
    big = target in canvases and canvases[target]["w"] * canvases[target]["h"] > 1_000_000
    h["undo"].append(_snapshot_of(canvases.get(target)))
    del h["undo"][: max(0, len(h["undo"]) - (3 if big else 20))]
    h["redo"].clear()
    return h


def _with_history(fn):
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        target = next((bound.arguments[k] for k in MUTATING[fn.__name__] if bound.arguments.get(k)), None)
        h = _push_history(target) if target else None
        try:
            return fn(*args, **kwargs)
        except Exception:
            if h is not None and h["undo"]:
                h["undo"].pop()
            raise

    return inner


_orig_tool = mcp.tool


def _tool(*a, **k):
    deco = _orig_tool(*a, **k)

    def wrap(fn):
        return deco(_with_history(fn) if fn.__name__ in MUTATING else fn)

    return wrap


mcp.tool = _tool


PALETTES = {
    "pastel": {
        "rosa": "#FFB3C6", "coral": "#FFADAD", "durazno": "#FFCBA4",
        "amarillo": "#FFF3B0", "menta": "#B5EAD7", "verde": "#C7E8B0",
        "celeste": "#A0D2EB", "lavanda": "#CDB4DB", "lila": "#E0BBE4",
        "crema": "#FFF8E7", "gris": "#E8E8E8",
    },
    "oscuros": {
        "negro_azulado": "#0F0F1E", "azul_noche": "#1B2A49", "vino": "#4A0E2E",
        "morado": "#3B1F5C", "verde_bosque": "#1E3D2F", "petroleo": "#134E4A",
        "cafe": "#3E2A1F", "rojo_oscuro": "#6B1E1E", "naranja_oscuro": "#7A3E12",
        "gris_oscuro": "#2D2D3A",
    },
    "claros": {
        "blanco": "#FFFFFF", "hueso": "#F5F0E6", "cielo": "#CDE7FF",
        "limon": "#F4FBC8", "rosa_claro": "#FFE0EC", "menta_clara": "#DDF7EB",
        "lila_claro": "#EADCF8", "durazno_claro": "#FFE8D6",
        "gris_claro": "#E6E6EA", "arena": "#F2E2C4",
    },
    "vivos": {
        "rojo": "#E63946", "naranja": "#FF8C42", "amarillo": "#FFD23F",
        "verde": "#3BB273", "turquesa": "#1FC8C8", "azul": "#3A86FF",
        "morado": "#8338EC", "rosa": "#FF006E", "negro": "#111111",
        "blanco": "#FFFFFF",
    },
    "tierra": {
        "cafe": "#6F4E37", "tierra": "#A47551", "arena": "#D9B382",
        "musgo": "#5E6B3A", "oliva": "#8A8F4A", "terracota": "#C4623F",
        "piedra": "#8D8D86", "carbon": "#3A3631", "hueso": "#EDE4D0",
    },
    "neon": {
        "fondo": "#0A0A14", "rosa_neon": "#FF2E97", "cian": "#00F0FF",
        "verde_neon": "#39FF14", "amarillo_neon": "#FAFF00",
        "morado_neon": "#B026FF", "naranja_neon": "#FF6A00",
        "azul_electrico": "#2D5BFF",
    },
    "grises": {
        "g0": "#000000", "g1": "#242424", "g2": "#494949", "g3": "#6D6D6D",
        "g4": "#929292", "g5": "#B6B6B6", "g6": "#DBDBDB", "g7": "#FFFFFF",
    },
    "gameboy": {
        "oscuro": "#0F380F", "medio": "#306230", "claro": "#8BAC0F",
        "muy_claro": "#9BBC0F",
    },
}

PALETTES["pastel"].update({
    "albaricoque": "#FFD8B1", "salmon": "#FFC4B5", "limon": "#FDFD96",
    "pistache": "#D4F0A8", "aqua": "#B8F2E6", "azul_bebe": "#BDE0FE",
    "azul_lavanda": "#B9C3F0", "malva": "#D8B4E2", "chicle": "#FFC8DD",
    "vainilla": "#FFF1C1", "arena": "#F3E5D0",
})
PALETTES["oscuros"].update({
    "azul_marino": "#0B1F3A", "indigo": "#26215C", "ciruela": "#3D1B3B",
    "bosque_profundo": "#14281D", "verde_pino": "#0F3B2E",
    "chocolate": "#2B1810", "granate": "#5A0F1F", "gris_carbon": "#1E1E24",
    "negro": "#08080C", "azul_acero": "#243B53", "oliva_oscuro": "#3B3F1E",
    "magenta_oscuro": "#5C1A4A", "cobre_oscuro": "#5C3317",
    "turquesa_oscuro": "#0E4D52",
})
PALETTES["claros"].update({
    "amarillo_claro": "#FFF9C4", "celeste_claro": "#E3F4FF",
    "verde_claro": "#E4F7D2", "coral_claro": "#FFDAD4",
    "lavanda_clara": "#EFE6FA", "gris_perla": "#F2F2F5", "marfil": "#FFFFF0",
    "rosa_palo": "#FBE4E4", "aqua_claro": "#D9FBF4", "crema": "#FFF8E7",
})
PALETTES["vivos"].update({
    "carmesi": "#DC143C", "naranja_fuerte": "#FF6B00", "dorado": "#FFC300",
    "lima": "#A7E22E", "esmeralda": "#00A86B", "cian": "#00B4D8",
    "azul_rey": "#1D4ED8", "violeta": "#6D28D9", "fucsia": "#FF2BD6",
    "marron": "#8B4513", "gris": "#808080",
})
PALETTES["tierra"].update({
    "ocre": "#CC9544", "siena": "#A0522D", "barro": "#8B5E3C",
    "arcilla": "#B66A50", "pizarra": "#5C6670", "lino": "#E9DFC8",
    "caqui": "#BDB76B", "herrumbre": "#8E3B1F", "bosque": "#3F5230",
    "arena_clara": "#E8D5B5", "roca_oscura": "#4A4540", "salvia": "#9CAF88",
})
PALETTES["neon"].update({
    "rojo_neon": "#FF3131", "lima_neon": "#CCFF00", "turquesa_neon": "#00FFC8",
    "magenta_neon": "#FF00FF", "azul_neon": "#1F51FF",
    "durazno_neon": "#FF9966", "blanco_neon": "#F4FFFF",
})
# Tonos de piel de muy clara a muy oscura. Combínalos con @+1 / @-1 para luz y sombra.
PALETTES["piel"] = {
    "porcelana": "#FBE5D8", "marfil": "#F6D5BF", "rosado_claro": "#F2C4B1",
    "durazno": "#F0C09A", "beige": "#E8B88A", "oliva_claro": "#D8A878",
    "dorado": "#D9A066", "bronceado": "#C68E5E", "canela": "#B87C4C",
    "almendra": "#A8744F", "caramelo": "#9C6840", "moreno": "#8A5A3B",
    "cafe_claro": "#7A4A2E", "cafe": "#6B3F26", "chocolate": "#5A3320",
    "cafe_oscuro": "#4A2A1A", "ebano": "#3A2216", "ebano_profundo": "#2C1A12",
}
# Detalles para la piel: rubor, labios, sombras y brillos.
PALETTES["piel_detalles"] = {
    "rubor_claro": "#F4A6A0", "rubor_medio": "#E08A82", "rubor_oscuro": "#B8605A",
    "labios_claro": "#D9777F", "labios_medio": "#B5545E", "labios_oscuro": "#7E3038",
    "sombra_clara": "#D49A86", "sombra_media": "#A8664E", "sombra_oscura": "#6A3A2A",
    "brillo_claro": "#FFF0E4", "brillo_medio": "#F2C9A8", "brillo_oscuro": "#8F5A42",
}
PALETTES["pelo"] = {
    "negro": "#1A1412", "castano_oscuro": "#3B2417", "castano": "#5C3A21",
    "castano_claro": "#8A5A32", "rubio_oscuro": "#A67C3D", "rubio": "#D4A94E",
    "rubio_claro": "#E8D08A", "pelirrojo": "#A8431F", "rojo": "#C4562B",
    "gris": "#9A9A9A", "plata": "#C9CED6", "blanco": "#EDEDED",
}

# Familias de color. Los códigos de la lista del usuario van tal cual; el resto son extras.
PALETTES["rojos"] = {
    "rojo_puro": "#FF0000", "escarlata": "#FF2400", "carmesi": "#DC143C",
    "rojo_cereza": "#D2042D", "rojo_fuego": "#B22222", "rojo_oscuro": "#8B0000",
    "rojo_sangre": "#801212", "rubi": "#9B111E", "granate": "#800020",
    "ladrillo": "#CB4154", "tomate": "#FF6347", "coral": "#FF7F50",
    "salmon": "#FA8072", "salmon_claro": "#FFA07A",
}
PALETTES["naranjas"] = {
    "naranja_puro": "#FFA500", "naranja_fuerte": "#FF8C00", "naranja_rojizo": "#FF4500",
    "mandarina": "#F28500", "zanahoria": "#ED9121", "calabaza": "#FF7518",
    "ambar": "#FFBF00", "durazno": "#FFDAB9", "melocoton": "#FFE5B4",
    "cobre": "#B87333", "naranja_quemado": "#CC5500",
}
PALETTES["amarillos"] = {
    "amarillo_puro": "#FFFF00", "dorado": "#FFD700", "canario": "#FFEF00",
    "amarillo_limon": "#FFF44F", "maiz": "#FBEC5D", "amarillo_pastel": "#FDFD96",
    "crema": "#FFFDD0", "champan": "#F7E7CE", "mostaza": "#E1AD01",
    "miel": "#EB9605", "oro_viejo": "#CFB53B",
}
PALETTES["verdes"] = {
    "verde_puro": "#00FF00", "verde_menta": "#00FA9A", "verde_agua": "#98FB98",
    "verde_pasto": "#7CFC00", "verde_lima": "#32CD32", "verde_manzana": "#8DB600",
    "verde_esmeralda": "#50C878", "verde_jade": "#00A86B", "verde_mar": "#2E8B57",
    "verde_bosque": "#228B22", "verde_oscuro": "#006400", "verde_oliva": "#808000",
    "verde_militar": "#4B5320", "verde_salvia": "#9CAF88", "verde_azulado": "#01796F",
}
PALETTES["azules"] = {
    "azul_puro": "#0000FF", "azul_marino": "#000080", "cian": "#00FFFF",
    "azul_celeste": "#87CEEB", "azul_cielo": "#00BFFF", "azul_bebe": "#89CFF0",
    "azul_electrico": "#7DF9FF", "azul_rey": "#4169E1", "azul_cobalto": "#0047AB",
    "azul_zafiro": "#0F52BA", "azul_acero": "#4682B4", "azul_medianoche": "#191970",
    "azul_pizarra": "#6A5ACD", "turquesa": "#40E0D0", "cian_oscuro": "#008B8B",
}
PALETTES["morados"] = {
    "purpura": "#800080", "azul_violeta": "#8A2BE2", "lavanda": "#E6E6FA",
    "violeta": "#EE82EE", "orquidea": "#DA70D6", "magenta": "#FF00FF",
    "indigo": "#4B0082", "amatista": "#9966CC", "lila": "#C8A2C8",
    "malva": "#E0B0FF", "ciruela": "#8E4585", "berenjena": "#614051",
    "morado_oscuro": "#301934",
}
PALETTES["rosas"] = {
    "rosa_puro": "#FFC0CB", "rosa_palido": "#FFD1DC", "rosa_fuerte": "#FF69B4",
    "rosa_intenso": "#FF1493", "rosa_mexicano": "#E4007C", "frambuesa": "#E30B5C",
    "fresa": "#FC5A8D", "rosa_chicle": "#FF85A2", "rosa_claro": "#F4C2C2",
    "rosa_empolvado": "#D8A7B1", "rosa_viejo": "#C08081",
}
PALETTES["marrones"] = {
    "marron_puro": "#964B00", "ocre_chocolate": "#D2691E", "marron_silla": "#8B4513",
    "chocolate": "#7B3F00", "cafe": "#6F4E37", "cafe_oscuro": "#3B2417",
    "sepia": "#704214", "tierra": "#8B5A2B", "castano": "#954535",
    "caramelo": "#C68E17", "bronce": "#CD7F32", "tostado": "#D2B48C",
    "trigo": "#F5DEB3", "arena": "#C2B280", "beige": "#F5F5DC",
}
PALETTES["neutros"] = {
    "blanco": "#FFFFFF", "gris_humo": "#F5F5F5", "gris_perla": "#EAEAEA",
    "gris_claro": "#D3D3D3", "gris_plata": "#C0C0C0", "gris_medio": "#808080",
    "gris_pizarra": "#708090", "gris_oscuro": "#404040", "gris_carbon": "#36454F",
    "gris_grafito": "#2F2F2F", "negro": "#000000", "marfil": "#FFFFF0",
    "hueso": "#E3DAC9",
}

# Gama extendida (lista del usuario, códigos tal cual).
PALETTES["rojos"].update({
    "rojo_anaranjado": "#FF4500", "rojo_neon": "#FF4500", "carmesi_intenso": "#DC143C",
    "rojo_ladrillo": "#B22222", "rojo_sangre_intenso": "#C00000",
})
PALETTES["rosas"].update({
    "rosa_profundo": "#FF1493", "rosa_viejo_pastel": "#E68FAC",
    "rosa_coral_melon": "#FFE4E1",
})
PALETTES["naranjas"].update({
    "naranja_oscuro": "#FF8C00", "marron_arena": "#F4A460",
})
PALETTES["amarillos"].update({
    "amarillo_mostaza": "#E9D66B", "amarillo_crema": "#FFFACD",
    "amarillo_papaya": "#FFEFD5",
})
PALETTES["verdes"].update({
    "verde_lima_brillante": "#32CD32", "verde_pino": "#006400",
    "verde_pistacho": "#9ACD32", "verde_chartreuse": "#ADFF2F",
    "verde_mar_claro": "#20B2AA", "verde_trebol": "#3CB371",
    "verde_cemento": "#8FBC8F",
})
PALETTES["azules"].update({
    "azul_electrico_dodger": "#1E90FF", "azul_real": "#4169E1",
    "azul_marino_oscuro": "#00008B", "azul_pastel": "#A0C0D6",
    "azul_turquesa_oscuro": "#008080", "trullo": "#008080",
    "turquesa_claro": "#40E0D0",
})
PALETTES["morados"].update({
    "anil": "#4B0082", "morado_intermedio": "#9370DB", "purpura_pizarra": "#483D8B",
    "lila_claro": "#D8BFD8", "color_ciruela": "#DDA0DD", "orquidea_intenso": "#BA55D3",
})
PALETTES["marrones"].update({
    "marron_cuero": "#8B4513", "siena_tostado": "#A0522D", "marron_peru": "#CD853F",
    "marron_rosaceo": "#BC8F8F", "madera_clara": "#DEB887", "piel_bronceado": "#D2B48C",
})
PALETTES["neutros"].update({
    "gris_ganso": "#DCDCDC", "gris_plomo": "#708090", "gris_pizarra_oscuro": "#2F4F4F",
    "blanco_hielo": "#F0F8FF", "blanco_humo": "#F5F5F5", "blanco_seda": "#FFF8DC",
})

# Colecciones nuevas (lista del usuario, códigos tal cual).
PALETTES["desierto"] = {
    "madera_de_camello": "#C19A6B", "gris_jengibre": "#C19A6B",
    "arena_de_desierto": "#C2B280", "tierra_de_siena_natural": "#E1A95F",
    "siena_tostado_oscuro": "#A0522D", "orquidea_opaco": "#E6A8D7",
    "marron_ladrillo_claro": "#B5651D",
}
PALETTES["calidos"] = {
    "oro_rosa": "#B76E79", "rojo_terracota": "#C23B22", "rojo_carmin_oscuro": "#990000",
    "amarillo_ambar": "#E3A857", "ocre_mostaza_intenso": "#CC7722", "amarillo_pera": "#D1E231",
}
PALETTES["nordicos"] = {
    "blanco_hueso": "#EFEFDE", "crema_de_leche": "#FFFDD0", "lino": "#FAF0E6",
    "gris_alabastro": "#EAE6E1", "gris_platina_claro": "#D3D3D3", "gris_ceniza_oscuro": "#A9A9A9",
}
PALETTES["noche"] = {
    "negro_digital": "#121212", "negro_carbon": "#1B1B1B", "negro_azabache": "#232B2B",
    "gris_grafito": "#343434", "marron_vampiro": "#3D0C02", "azul_espacial": "#191970",
}
PALETTES["joyas_metales"] = {
    "oro_metalico": "#D4AF37", "oro_antiguo": "#CFB53B", "oro_puro": "#FFD700",
    "plata_brillante": "#C0C0C0", "platino": "#E5E4E2", "cobre": "#B87333",
    "bronce": "#CD7F32", "esmeralda_oscuro": "#043927", "zafiro": "#0F52BA",
    "rubi": "#E0115F",
}
PALETTES["verdes_organicos"] = {
    "verde_ejercito": "#4B5320", "verde_cazador": "#355E3B", "verde_camuflaje": "#4A5D4E",
    "oliva_seco": "#808000", "verde_cesped_profundo": "#567D46", "verde_mar_oscuro": "#2E8B57",
    "cian_electrico": "#00FFFF", "verde_chartreuse_tradicional": "#7FFF00",
}
PALETTES["azules_profundos"] = {
    "azul_oxford": "#002147", "azul_prusia": "#003366", "azul_cobalto": "#0047AB",
    "azul_azure": "#007FFF", "azul_neon_claro": "#0080FF", "azul_glaciar": "#6082B6",
    "azul_pizarra_griseaceo": "#708090",
}

# Tierras exóticas, rocas y minerales: los primeros 7 son de la lista del usuario,
# el resto son extras.
PALETTES["minerales"] = {
    "marron_sepia": "#704214", "marron_champana": "#A0785A", "vara_de_oro_oscura": "#B8860B",
    "ambar_profundo": "#E3A857", "gris_humo_de_cafe": "#4A3B32", "marron_cafe_oscuro": "#5C4033",
    "canela_suave": "#D2B48C",
    # extras
    "granito": "#8B8680", "basalto": "#3A3A3C", "obsidiana": "#0A0A0F",
    "cuarzo_rosa": "#F7CAC9", "lapislazuli": "#26619C", "malaquita": "#0BDA51",
    "amatista_oscura": "#6A3D9A", "pirita": "#C9B037", "jaspe_rojo": "#A8402B",
}
PALETTES["industriales"] = {
    "gris_carbon_vegetal": "#36454F", "gris_acero_naval": "#536878",
    "gris_pizarra_mate": "#708090", "gris_azulado_fosil": "#8C92AC",
    "gris_cadmio": "#A9A9A9", "blanco_lavanda": "#E6E6FA",
}
PALETTES["azules"]["azul_denim"] = "#3B5998"
# Extras: cielo y agua
PALETTES["cielo_agua"] = {
    "cielo_diurno": "#87CEEB", "cielo_despejado": "#6EC6FF", "cielo_nublado": "#B0BEC5",
    "nube": "#F4F7FA", "tormenta": "#546E7A", "amanecer": "#FFB88C",
    "atardecer": "#FF7E5F", "crepusculo": "#6B5B95", "noche_estrellada": "#0B1026",
    "lago": "#4F8FBF", "mar_tropical": "#00B8D4", "aguamarina": "#7FFFD4",
    "espuma_de_mar": "#D4F1F4", "mar_profundo": "#0A3D62", "hielo": "#CFEFFF",
    "niebla": "#DDE3E8",
}

# ~200 tonos extra con nombres temáticos.
PALETTES["flores"] = {
    "rosa_peonia": "#F4A9C0", "rosa_camelia": "#E8869F", "rosa_cerezo": "#FFB7C5",
    "orquidea_blanca": "#F5EDF6", "lirio": "#FFF5E6", "girasol": "#F9C922",
    "margarita": "#FDFBF2", "amapola": "#E8402C", "hortensia_azul": "#7B9BD1",
    "hortensia_rosa": "#E7A1C9", "lavanda_flor": "#B497D6", "jazmin": "#FFF3C4",
    "tulipan_morado": "#7D3C98", "cempasuchil": "#FF9E1B", "nomeolvides": "#7FB2E5",
    "rosa_roja": "#B3122B",
}
PALETTES["frutas"] = {
    "fresa": "#E8355B", "frambuesa_madura": "#C2185B", "arandano": "#4F5BA6",
    "mora": "#5B2A6B", "uva": "#6F2C91", "ciruela_roja": "#8E1E3B",
    "cereza_negra": "#3B0A1E", "manzana_roja": "#C8102E", "manzana_verde": "#A4C639",
    "pera_verde": "#C9D47E", "limon": "#F7E463", "naranja": "#F28C28",
    "mango": "#FFB347", "papaya": "#FF8A5C", "sandia": "#FC6C85", "kiwi": "#8EE53F",
    "platano": "#FFE135", "durazno_maduro": "#FFB085", "guayaba": "#F4A3A8",
    "maracuya": "#F2B632", "granada": "#B5173B", "higo": "#6C3A52",
    "pitahaya": "#E4457B", "limon_verde": "#B7E24F", "melon": "#E6D690",
}
PALETTES["dulces"] = {
    "algodon_de_azucar": "#FFB7E4", "caramelo_azul": "#6EC1FF", "menta_helada": "#C4F5E6",
    "chocolate_leche": "#7B4B2A", "chocolate_amargo": "#3C1F14", "vainilla_dulce": "#F3E5AB",
    "fresa_crema": "#FFC6D3", "limon_gomita": "#FFF176", "uva_gomita": "#9A6FCF",
    "naranja_gomita": "#FF9F43", "manzana_caramelizada": "#C1272D", "dulce_de_leche": "#B97A45",
    "malvavisco": "#FFF2F2", "pistache_helado": "#B5D99C", "turron": "#E8D7B5",
    "chicle_azul": "#8FD3FF",
}
PALETTES["comida"] = {
    "tortilla": "#E5C98A", "maiz_tostado": "#D9A441", "chile_rojo": "#B1281A",
    "chile_verde": "#4F7A28", "aguacate": "#5A7B2C", "aguacate_pulpa": "#C5D86D",
    "frijol": "#4A2C1A", "jitomate": "#E2432A", "cebolla_morada": "#8E4A7B",
    "limon_mexicano": "#A8C03A", "mole": "#3A1F16", "pan_dulce": "#D69E5E",
    "queso": "#F6D55C", "crema_agria": "#FAF3E0", "cafe_de_olla": "#5E3A28",
    "horchata": "#F2E8D5", "jamaica": "#8B1A3A", "tamarindo": "#7A4A2B",
}
PALETTES["madera"] = {
    "pino_claro": "#E0C097", "roble": "#B08B5A", "nogal": "#4B3621", "cedro": "#9A5B3A",
    "caoba": "#6B2B1A", "ebano_madera": "#2B1D14", "cerezo_madera": "#8B4A2B",
    "bambu": "#C9B26D", "abedul": "#E8D9B8", "teca": "#9B7B4E", "corcho": "#B9966B",
    "ceniza_madera": "#C8B79A",
}
PALETTES["gemas"] = {
    "diamante": "#E8F4FA", "esmeralda_gema": "#046307", "rubi_paloma": "#8B0A1A",
    "zafiro_gema": "#082567", "topacio": "#FFC87C", "amatista_clara": "#B79AE0",
    "turquesa_gema": "#30B9B2", "jade_gema": "#7CB69D", "perla": "#F0EAD6",
    "ojo_de_tigre": "#A66F1F", "granate_gema": "#733635", "citrino": "#E4D00A",
    "aguamarina_gema": "#7FDBDA", "opalo": "#A8C3BC", "coral_rojo": "#E8503A",
}
PALETTES["espacio"] = {
    "nebulosa_rosa": "#C45AB3", "nebulosa_azul": "#3A4FBF", "galaxia_morada": "#5B2C83",
    "sol_amarillo": "#FDB813", "luna": "#D8D8E0", "marte": "#C1440E", "jupiter": "#C99039",
    "saturno": "#E3C07E", "neptuno": "#3E54E8", "urano": "#7DE8E8", "venus": "#E8CDA2",
    "mercurio": "#9C9C9C", "cometa": "#BFE8FF", "vacio": "#05050C",
    "aurora_verde": "#3EF7A0", "supernova": "#FF6B35",
}
PALETTES["ojos"] = {
    "ojo_cafe": "#4B2E1A", "ojo_miel": "#B5812E", "ojo_verde": "#4F7942",
    "ojo_azul": "#4A90C8", "ojo_gris": "#8A9BA8", "ojo_avellana": "#8E6B3E",
    "ojo_negro": "#120C0A", "ojo_violeta": "#7A5FB0",
}
PALETTES["otono"] = {
    "hoja_roja": "#B7311F", "hoja_naranja": "#E27D2B", "hoja_amarilla": "#E8B83A",
    "hoja_seca": "#8C5A2B", "musgo_claro": "#8FA05A", "helecho": "#5E8C4A",
    "corteza": "#6B4F3A", "rama": "#8A6A4A", "baya_roja": "#C0272D",
    "hongo_pardo": "#A68A64", "niebla_bosque": "#C5D1C0", "tronco_oscuro": "#3A2B20",
}
PALETTES["invierno"] = {
    "nieve": "#F8FBFF", "hielo_azul": "#BFE3F5", "escarcha": "#E1EEF7",
    "pino_nevado": "#2F5D50", "nieve_sombra": "#C8D6E5", "cielo_invernal": "#B5C9DB",
    "bufanda_roja": "#C0392B", "gorro_azul": "#2E6DA4", "chocolate_caliente": "#5A3A2E",
    "fogata": "#F57C00",
}
PALETTES["playa"] = {
    "arena_playa": "#F2D9A0", "arena_mojada": "#C9A66B", "ola": "#4DB6C9",
    "espuma": "#EAF7F7", "concha": "#F4D6CF", "palmera": "#3F7F4F",
    "sol_playa": "#FFD84D", "sombrilla_roja": "#D9382B", "cielo_playa": "#6EC1E4",
    "coco_marron": "#6B4423",
}
PALETTES["neon_extra"] = {
    "neon_fucsia": "#FF10F0", "neon_cian": "#04D9FF", "neon_verde": "#0FFF50",
    "neon_naranja": "#FF5F1F", "neon_amarillo": "#E7FF00", "neon_morado": "#BC13FE",
    "neon_rojo": "#FF073A", "neon_azul": "#4D4DFF", "neon_rosa": "#FF6EC7",
    "neon_lima": "#BFFF00", "neon_turquesa": "#00FFD5",
}
PALETTES["pastel_extra"] = {
    "pastel_gris_azulado": "#C7D3DD", "pastel_oliva": "#D8DDB0", "pastel_terracota": "#E8B8A0",
    "pastel_turquesa": "#A8E6E2", "pastel_mantequilla": "#FFF4B8", "pastel_rosa_nude": "#F2D1C9",
    "pastel_celeste_polvo": "#C9DDF0", "pastel_lila_humo": "#D5C9E6",
    "pastel_verde_salvia": "#C5D5C0", "pastel_naranja_cremoso": "#FFD3B0",
    "pastel_rojo_suave": "#F4A9A0", "pastel_azul_hielo": "#DCEEF9",
    "pastel_arena": "#EADFCB", "pastel_malva": "#E3C6D8",
}
PALETTES["oscuros_extra"] = {
    "azul_petroleo_noche": "#0D2B3A", "bosque_nocturno": "#0B1F17", "vino_negro": "#2A0A14",
    "tinta_morada": "#1D0F2E", "carbon_verdoso": "#1C2622", "cafe_negro": "#1F130C",
    "azul_tinta": "#0A1128", "rojo_sombra": "#3A0D12", "gris_tormenta": "#2A2F3A",
    "pizarra_nocturna": "#1E2733", "verde_abismo": "#06241C", "marron_abismo": "#24150E",
    "morado_vacio": "#150B22", "negro_azulado_profundo": "#050814",
}
PALETTES["claros_extra"] = {
    "blanco_algodon": "#FBFAF5", "blanco_leche": "#FFFEF7", "crema_batida": "#FFF9E6",
    "rosa_algodon": "#FFF0F3", "azul_nube": "#EEF5FB", "verde_agua_clara": "#EEF8F1",
    "lila_neblina": "#F3EEF9", "amarillo_mantequilla": "#FFF8D6", "durazno_espuma": "#FFEEE2",
    "gris_papel": "#F0EFEA", "arena_suave": "#F6EEDC", "hielo_suave": "#EAF7FB",
    "menta_suave": "#E9FAF2", "coral_suave": "#FFE9E4",
}
PALETTES["grises_calidos_frios"] = {
    "gris_calido_1": "#E6E1DA", "gris_calido_2": "#CFC8BF", "gris_calido_3": "#B3AAA0",
    "gris_calido_4": "#8E857B", "gris_calido_5": "#6A625A", "gris_calido_6": "#47403A",
    "gris_frio_1": "#E3E8EE", "gris_frio_2": "#C8D0DA", "gris_frio_3": "#A3AEBB",
    "gris_frio_4": "#7C8897", "gris_frio_5": "#58636F", "gris_frio_6": "#38414B",
}

# Más pieles. Se combinan con @+1 / @-1 para luz y sombra.
PALETTES["piel_fitzpatrick"] = {  # escala Fitzpatrick (tipos I a VI)
    "tipo_1_muy_clara": "#F9E4D8", "tipo_2_clara": "#F1CFB8",
    "tipo_3_media_clara": "#E2B590", "tipo_4_media_morena": "#C48E5E",
    "tipo_5_morena": "#8F5D3B", "tipo_6_muy_oscura": "#4B2E22",
}
PALETTES["piel_monk"] = {  # escala Monk (10 tonos, de más clara a más oscura)
    "monk_01": "#F6EDE4", "monk_02": "#F3E7DB", "monk_03": "#F7EAD0",
    "monk_04": "#EADABA", "monk_05": "#D7BD96", "monk_06": "#A07E56",
    "monk_07": "#825C43", "monk_08": "#604134", "monk_09": "#3A312A",
    "monk_10": "#292420",
}
PALETTES["piel_calido"] = {  # subtono cálido (dorado, durazno), 8 niveles
    "calido_1": "#FBE3D0", "calido_2": "#F5D0B0", "calido_3": "#EDBB8E",
    "calido_4": "#DFA270", "calido_5": "#C98A57", "calido_6": "#A86A3C",
    "calido_7": "#7E4A27", "calido_8": "#52301B",
}
PALETTES["piel_frio"] = {  # subtono frío (rosado, rojizo), 8 niveles
    "frio_1": "#FBE4E0", "frio_2": "#F4CFCB", "frio_3": "#E9B5B0",
    "frio_4": "#D79A96", "frio_5": "#BC7B79", "frio_6": "#965A5A",
    "frio_7": "#6E3E40", "frio_8": "#452628",
}
PALETTES["piel_neutro"] = {  # subtono neutro, 8 niveles
    "neutro_1": "#F8E5D8", "neutro_2": "#EFD3BF", "neutro_3": "#E0B9A0",
    "neutro_4": "#CC9F83", "neutro_5": "#B58467", "neutro_6": "#8F6249",
    "neutro_7": "#684332", "neutro_8": "#432A20",
}
PALETTES["piel_oliva"] = {  # subtono oliva (verdoso), 8 niveles
    "oliva_1": "#F0DFC0", "oliva_2": "#E3CBA0", "oliva_3": "#D1B282",
    "oliva_4": "#BA9565", "oliva_5": "#9C7A4C", "oliva_6": "#7A5B37",
    "oliva_7": "#563F25", "oliva_8": "#35261A",
}
PALETTES["piel_marcas"] = {  # pecas, lunares, labios, uñas, dientes...
    "pecas_claras": "#C98E6B", "pecas_oscuras": "#7A4A32", "lunares": "#5A3A2A",
    "cicatriz_clara": "#E8B7A8", "cicatriz_oscura": "#8A5A4A",
    "quemadura_de_sol": "#E88A6E", "marca_de_bronceado": "#F5D5BE",
    "ojeras_claras": "#C9A0A5", "ojeras_oscuras": "#5E3B3A", "venas_azuladas": "#8FA3BF",
    "mejillas_frias": "#F2A7B0", "nariz_roja": "#E9857F",
    "labios_rosados": "#E8A0A8", "labios_nude": "#C98F85", "labios_cafe": "#8A4B43",
    "labios_morados": "#7B3F5A", "encias": "#D9747C", "unas_rosa": "#F3C1C0",
    "unas_nude": "#EBCBB8", "dientes": "#F7F3E8", "dientes_sombra": "#DCD3BE",
    "blanco_del_ojo": "#F4F1EA",
}
PALETTES["piel_estados"] = {
    "sonrojada": "#F2A89E", "palida_enferma": "#D8D8C0", "congelada": "#BFD3E6",
    "quemada": "#C26A4A", "sudor_brillo": "#F6DCC8", "sucia_barro": "#8A6B4A",
    "mojada_sombra": "#B58467", "moreton": "#7A4F8A",
}
PALETTES["piel_fantasia"] = {
    "vampiro": "#E3E1E8", "fantasma": "#E8F0F5", "esqueleto": "#EDE6D3",
    "momia": "#CBB896", "zombi": "#8FA882", "orco_verde": "#5E8B3A",
    "orco_oscuro": "#3D5A2A", "goblin": "#7DA84A", "bruja_verde": "#6FA05A",
    "troll_gris": "#7C8A82", "demonio_rojo": "#B02A2A", "demonio_morado": "#6C3A8C",
    "elfo_nocturno": "#5A6FA8", "hada_rosa": "#F4B6E0", "sirena_turquesa": "#4FC4C4",
    "genio_azul": "#3F7FD1", "alien_verde": "#8CD87A", "alien_gris": "#A7B1B5",
    "dragon_dorado": "#C99A2E", "golem_piedra": "#8A8478", "robot_plata": "#B8C0C8",
    "muerto_azul": "#6F8FA3",
}

# Todos los azules, por tipo.
PALETTES["azules_claros"] = {
    "azul_alicia": "#F0F8FF", "azul_leche": "#E8F1F8", "azul_hielo_palido": "#DCEEFB",
    "azul_niebla": "#D6E6F2", "azul_algodon": "#C9E4F5", "azul_lavanda_claro": "#C7D2F0",
    "azul_columbia": "#B9D9EB", "azul_cielo_matutino": "#B5DFF5", "azul_polvo": "#B0E0E6",
    "azul_acero_claro": "#B0C4DE", "azul_claro": "#ADD8E6", "azul_cielo_pastel": "#A7D3F2",
    "azul_cerulean_palido": "#9BC4E2", "azul_aciano_claro": "#93CCEA",
    "azul_cielo_claro": "#87CEFA", "azul_maya": "#73C2FB",
}
PALETTES["azules_medios"] = {
    "azul_cielo": "#87CEEB", "azul_hielo_medio": "#71A6D2", "azul_vista": "#7C9ED9",
    "azul_aire": "#5D8AA8", "azul_carolina": "#4B9CD3", "azul_aciano": "#6495ED",
    "azul_acero_medio": "#4682B4", "azul_real_medio": "#4169E1", "azul_cielo_profundo": "#00BFFF",
    "azul_dodger": "#1E90FF", "azul_azure": "#007FFF", "azul_pacifico": "#1CA9C9",
    "azul_cerulean": "#007BA7", "azul_bondi": "#0095B6", "azul_oceano": "#0077BE",
    "azul_jeans": "#1560BD", "azul_mar_medio": "#006994",
}
PALETTES["azules_oscuros"] = {
    "azul_marino_clasico": "#000080", "azul_oscuro_puro": "#00008B", "azul_duque": "#00009C",
    "azul_medianoche_oscuro": "#191970", "azul_oxford_oscuro": "#002147",
    "azul_prusia_oscuro": "#003153", "azul_yale": "#00356B", "azul_indigo_tinte": "#00416A",
    "azul_delft": "#1F305E", "azul_cadete_espacial": "#1D2951", "azul_policia": "#374F6B",
    "azul_egipcio": "#1034A6", "azul_klein": "#002FA7", "azul_zafiro_profundo": "#082567",
    "azul_noche_cerrada": "#0A1F44", "azul_petroleo_oscuro": "#0B2F4A", "azul_abismo": "#020C1F",
}
PALETTES["azules_grisaceos"] = {
    "azul_pizarra_gris": "#708090", "azul_pizarra_claro": "#778899", "azul_glaciar_gris": "#6082B6",
    "azul_humo": "#8BA3B8", "azul_acero_gris": "#5B7C99", "azul_tormenta": "#4A6275",
    "azul_cadete": "#5F9EA0", "azul_piedra": "#7D93A6", "azul_ceniza": "#A9B8C6",
    "azul_peltre": "#8A9BA8", "azul_niebla_densa": "#9FB0BF", "azul_pizarra_profundo": "#2F4858",
    "azul_carbon": "#2B3A47", "azul_lluvia": "#6E8CA0",
}
PALETTES["azules_verdosos"] = {
    "turquesa_clasico": "#40E0D0", "turquesa_medio": "#48D1CC", "turquesa_intenso": "#00CED1",
    "turquesa_palido": "#AFEEEE", "cian_claro": "#E0FFFF", "cian_puro": "#00FFFF",
    "aguamarina_clara": "#7FFFD4", "aguamarina_media": "#66CDAA", "menta_helada": "#B8F2E6",
    "cristal_azul": "#7FDBDA", "piscina": "#4DD0E1", "caribe": "#00B5CC", "laguna": "#00A3AD",
    "mineral": "#3AA8C1", "verde_azulado_mar": "#20B2AA", "cian_oscuro_verdoso": "#008B8B",
    "verde_azulado": "#008080", "pino_de_mar": "#1B7F7A", "laguna_profunda": "#006D77",
}
PALETTES["azules_violaceos"] = {
    "periwinkle": "#CCCCFF", "campanilla": "#A2A2D0", "azul_lavanda_grisaceo": "#A2ADD0",
    "azul_pizarra_violeta": "#6A5ACD", "azul_pizarra_medio": "#7B68EE",
    "azul_pizarra_oscuro_v": "#483D8B", "azul_majorelle": "#6050DC", "azul_savoy": "#4B61D1",
    "azul_ultramar": "#4166F5", "azul_palatino": "#273BE2", "azul_pigmento": "#333399",
    "azul_zafre": "#0014A8", "azul_ultramar_profundo": "#120A8F", "indigo_clasico": "#4B0082",
    "indigo_persa": "#32127A",
}
PALETTES["azules_electricos"] = {
    "azul_electrico_claro": "#7DF9FF", "hielo_electrico": "#99FFFF", "neon_cian_azul": "#00F0FF",
    "azul_holograma": "#6FD3FF", "azul_ciber": "#00A8FF", "azul_digital": "#0A84FF",
    "azul_pantalla": "#1976FF", "azul_laser": "#0066FF", "azul_plasma": "#2E5BFF",
    "azul_neon_profundo": "#1F51FF", "cobalto_vivo": "#0047FF",
}
PALETTES["azules_naturales"] = {
    "cielo_mediodia": "#4FA3E0", "cielo_de_tormenta": "#6B7F94", "mar_abierto": "#1E6FA8",
    "rio": "#3E8FB0", "laguna_clara": "#3FB6C9", "glaciar": "#A5D8F3", "iceberg": "#8EC5E6",
    "hortensia": "#7C98C9", "aciano_flor": "#5A7FD6", "arandano_azul": "#46537F",
    "lapislazuli_azul": "#26619C", "mariposa_azul": "#2F86D6", "martin_pescador": "#1C9BD8",
    "pavo_real": "#0A6E8A", "plumas_azuladas": "#3C6E9E", "cuarzo_azul": "#A6C8E8",
}
PALETTES["azules_rampa"] = {  # un solo azul, de casi negro a casi blanco
    "azul_05": "#020B1A", "azul_10": "#061A33", "azul_20": "#0B3566", "azul_30": "#114E99",
    "azul_40": "#1A68C9", "azul_50": "#2F85E8", "azul_60": "#5CA3F0", "azul_70": "#85BDF5",
    "azul_80": "#B0D5F9", "azul_90": "#D6E8FC", "azul_95": "#EBF4FE", "azul_99": "#F7FBFF",
}

# Todos los morados, por tipo.
PALETTES["morados_claros"] = {
    "lavanda_blanca": "#F5F0FA", "lila_leche": "#EFE6F7", "morado_algodon": "#F0DDF7",
    "lavanda_rosada": "#EBD3F0", "orquidea_clara": "#E6C9F2", "violeta_palido": "#E0D4F5",
    "malva_luminoso": "#E0B0FF", "lila_chicle": "#E4B5F0", "amatista_palida": "#D9C2EE",
    "glicina": "#D8C8F0", "lila_suave": "#D8BFD8", "violeta_nube": "#D4C5F0",
    "lila_pastel": "#CDB4E8", "violeta_cielo": "#C9B8EA", "orquidea_palida": "#DDB8E8",
    "ciruela_pastel": "#DDA0DD",
}
PALETTES["morados_medios"] = {
    "morado_medio": "#9370DB", "orquidea_media": "#BA55D3", "orquidea_oscura": "#9932CC",
    "amatista_media": "#9966CC", "violeta_real": "#7851A9", "violeta_electrico": "#8F00FF",
    "morado_ametista": "#9B59B6", "morado_glicina": "#8E44AD", "morado_jacaranda": "#8767C7",
    "morado_iris": "#6F4E9E", "purpura_hierba": "#7D5BA6", "morado_cardo": "#9B7FBF",
    "morado_orquidea_intenso": "#A64CA6", "morado_uva_claro": "#9B6FC9",
}
PALETTES["morados_oscuros"] = {
    "purpura_clasico": "#800080", "purpura_vino": "#5C0F5C", "ciruela_oscura": "#5A1E5A",
    "purpura_obispo": "#5B2A7E", "uva_oscura": "#4B1D6B", "morado_realeza": "#4A2C7A",
    "morado_sombra": "#4D2A66", "berenjena": "#3F1D4A", "purpura_cardenal": "#3C0F4F",
    "morado_gotico": "#3A1451", "ciruela_negra": "#2D1535", "morado_noche": "#2E1A47",
    "violeta_oscuro": "#2B0F54", "morado_carbon": "#2A1F3A", "morado_medianoche": "#241040",
    "morado_tinta": "#1F0A33",
}
PALETTES["morados_rosados"] = {  # magentas, fucsias, orquídeas
    "magenta_puro": "#FF00FF", "magenta_electrico": "#EA00E0", "fucsia_vivo": "#FF2BD6",
    "violeta_rosado": "#EE82EE", "chicle_morado": "#E78AE0", "rosa_orquidea_claro": "#F2C2E9",
    "orquidea_rosada": "#DA70D6", "malva_rosado": "#D8A1D8", "rosa_morado": "#C77DDC",
    "uva_rosada": "#C03B9E", "fucsia_profundo": "#C2189B", "purpurina": "#B829D6",
    "ciruela_rosada": "#B565A7", "dalia": "#9E2A8A", "frambuesa_morada": "#A4306E",
    "magenta_oscuro": "#8B008B",
}
PALETTES["morados_azulados"] = {  # violetas y lavandas con tinte azul
    "lavanda_hielo": "#C4C3F2", "lavanda_cielo": "#B3A8F0", "lila_azulado": "#A79CE8",
    "lavanda_azulada": "#9E9AE1", "glicina_azul": "#8C82D9", "violeta_azulado": "#7B4FD6",
    "iris_azul": "#5D5FEF", "violeta_cielo_noche": "#5A4FCF", "morado_ultramar": "#5F4BB6",
    "violeta_tormenta": "#4E3FA3", "azul_ciruela": "#4D3B7D", "morado_zafiro": "#3F2F8F",
    "violeta_profundo_azul": "#35287A",
}
PALETTES["morados_grisaceos"] = {
    "niebla_violeta": "#E1DAE9", "ceniza_lila": "#D5CCDF", "lila_polvo": "#C9BED6",
    "lavanda_gris": "#B8AFC9", "malva_polvo": "#B79FAE", "glicina_gris": "#A89DB8",
    "violeta_peltre": "#8A7F99", "ciruela_ceniza": "#8E7F9B", "morado_humo": "#7C6F8E",
    "piedra_amatista": "#6E5E80", "gris_violeta": "#6B5F7A", "uva_gris": "#5C4F6B",
    "berenjena_gris": "#4A3F58", "tormenta_morada": "#3E3550",
}
PALETTES["morados_electricos"] = {  # neón y digitales
    "holograma_lila": "#C77DFF", "sintetizador": "#C957FF", "ultra_magenta": "#E01BFF",
    "neon_violeta": "#BC13FE", "morado_retrowave": "#B14AED", "pixel_morado": "#A020F0",
    "violeta_laser": "#9D00FF", "plasma_morado": "#8F3FFF", "ultravioleta": "#7A00FF",
    "luz_negra": "#6A00F4",
}
PALETTES["morados_naturales"] = {
    "lavanda_campo": "#9A7FCF", "brezo": "#A67EB8", "lila_flor": "#C8A2C8",
    "orquidea_flor": "#C06AC9", "hortensia_morada": "#9F7FC8", "crocus": "#8C5FBA",
    "col_morada": "#8A4F9E", "cebolla_morada_c": "#9A5B8C", "iris_flor": "#6A4FB0",
    "pensamiento": "#5B3A8F", "uva_madura": "#5E2A84", "ciruela_madura": "#7A2E6B",
    "mora_azul": "#4B3F72", "berenjena_fruta": "#4A2545", "betabel": "#6D1F4A",
    "amaranto": "#9F2B68",
}
PALETTES["morados_rampa"] = {  # un solo morado, de casi negro a casi blanco
    "morado_05": "#0F0518", "morado_10": "#1E0A33", "morado_20": "#3A1466", "morado_30": "#571F99",
    "morado_40": "#7330C7", "morado_50": "#9147E6", "morado_60": "#AB6AEE", "morado_70": "#C28FF3",
    "morado_80": "#D8B5F8", "morado_90": "#EBD9FB", "morado_95": "#F5ECFD", "morado_99": "#FBF8FF",
}

# Todos los rojos, por tipo.
PALETTES["rojos_claros"] = {
    "rojo_palido": "#FFE5E5", "rosa_rojizo_claro": "#FFD6D6", "rojo_algodon": "#FFC9C9",
    "salmon_palido": "#FFC4BE", "coral_claro": "#F8B4B0", "rojo_helado": "#FFB3B3",
    "rojo_durazno": "#FFA79A", "coral_suave_claro": "#FF9F8F", "rojo_pastel": "#FF9E9E",
    "rojo_melon": "#FF9C94", "fresa_clara": "#FF8FA3", "tomate_palido": "#FF8C7A",
    "rojo_amanecer": "#FF8A80", "rojo_suave": "#F28B82",
}
PALETTES["rojos_medios"] = {
    "rojo_geranio": "#E04F5F", "rojo_coral_vivo": "#FF4040", "rojo_tomate": "#FF6347",
    "rojo_candela": "#F03A2E", "rojo_fuego_medio": "#E53935", "rojo_cereza_vivo": "#DE3163",
    "rojo_fresa_madura": "#D9304F", "rojo_alizarina": "#E32636", "rojo_imperial": "#ED2939",
    "rojo_rubi_claro": "#E0115F", "rojo_frambuesa": "#E30B5C", "rojo_escarlata_medio": "#FF2400",
    "rojo_pasion": "#D81E3A", "rojo_lacre": "#D0312D", "rojo_cardenal": "#C41E3A",
}
PALETTES["rojos_oscuros"] = {
    "rojo_cranberry": "#9F1D35", "rojo_carmin_profundo": "#960018", "rojo_oscuro_clasico": "#8B0000",
    "rojo_teja": "#8C2F1F", "rojo_ladrillo_oscuro": "#7B1E1E", "rojo_cardenal_oscuro": "#7C0A1E",
    "rojo_sangre_seca": "#7A0A0A", "rojo_terciopelo": "#70101C", "rojo_burdeos": "#6D071A",
    "rojo_cobre_oscuro": "#6E2417", "rojo_cereza_oscuro": "#600A0A", "rojo_granate_oscuro": "#5C0A14",
    "rojo_madera_roja": "#5E1914", "rojo_caoba": "#4E0F0F", "rojo_sangre_de_toro": "#4D0000",
    "rojo_vino_negro": "#3D0710", "rojo_medianoche": "#2B0509",
}
PALETTES["rojos_anaranjados"] = {  # corales, terracotas, ladrillos
    "coral_clasico": "#FF7F50", "rojo_mandarina": "#FF5E3A", "rojo_fuego_naranja": "#FF5A1F",
    "rojo_atardecer": "#F2593A", "coral_profundo": "#F05A3F", "rojo_zanahoria_roja": "#E5532D",
    "terracota_clara": "#E2725B", "rojo_brasa": "#E8472B", "terracota_media": "#CB5B3D",
    "rojo_ocre": "#BF4F36", "rojo_ladrillo_caliente": "#B7472A", "rojo_pimenton": "#B8381E",
    "rojo_oxido": "#A63D26",
}
PALETTES["rojos_rosados"] = {
    "rojo_rubor": "#F0627A", "rojo_rosado": "#FF5C77", "rojo_sandia": "#FF4D6D",
    "rojo_amapola_rosada": "#EF476F", "rojo_rosa_intenso": "#E91E63", "rojo_frambuesa_viva": "#E4285C",
    "carmesi_vivo": "#DC143C", "rojo_cereza_rosado": "#D6336C", "rojo_labial": "#D6204F",
    "rojo_fucsia_rojizo": "#D1115F", "rojo_peonia_oscuro": "#C9184A",
}
PALETTES["rojos_vinos"] = {  # burdeos, borgoña y vinos
    "vino_espumoso_rosado": "#C77D8E", "vino_rosado": "#A4485C", "sangria": "#92000A",
    "tempranillo": "#8B2F3E", "borgona": "#800020", "cereza_en_vino": "#7D1E37",
    "vino_tinto": "#722F37", "vino_cocido": "#6F2A32", "merlot": "#5E1224",
    "oporto": "#5A1730", "malbec": "#4A1626", "vino_oscuro": "#4C0A1A", "syrah": "#3E1521",
}
PALETTES["rojos_grisaceos"] = {  # apagados, vintage
    "rojo_desvanecido": "#D6A3A0", "rojo_polvo": "#C98B8B", "rojo_rosa_seca": "#C4908F",
    "rojo_ceniza": "#B07F7F", "rojo_vintage": "#B5645B", "rojo_arcilla_gris": "#A56F6B",
    "rojo_ladrillo_viejo": "#A0594F", "rojo_teja_gris": "#9B5A52", "rojo_humo": "#8C6262",
    "rojo_cuero_rojo": "#8A4A44", "rojo_piedra": "#7A5252", "rojo_tinto_apagado": "#6B3A3D",
}
PALETTES["rojos_electricos"] = {  # neón y digitales
    "rojo_plasma": "#FF1744", "rojo_neon_rosado": "#FF2E63", "rojo_laser": "#FF1A1A",
    "rojo_led": "#FF2D2D", "rojo_alerta": "#FF3333", "neon_rojo_vivo": "#FF073A",
    "rojo_semaforo_digital": "#FF0033", "rojo_ciber": "#FF0040", "rojo_alarma": "#E60026",
}
PALETTES["rojos_naturales"] = {
    "sandia_pulpa": "#FF5B6E", "fresa_madura": "#E0314B", "amapola_petalo": "#E33A28",
    "coral_rojo_mar": "#E8503A", "tomate_maduro": "#D93B2B", "pimiento_rojo": "#C8321F",
    "manzana_madura": "#C0302A", "arandano_rojo": "#B3213B", "cereza_fruta": "#B1182C",
    "rosa_roja_petalo": "#A8132B", "ladrillo_cocido": "#A9442C", "granada_semilla": "#A3182E",
    "chile_guajillo": "#A3301F", "sangre_de_dragon": "#9C1C22", "chile_rojo_seco": "#9B2B1B",
    "grana_cochinilla": "#8F1D2C", "betabel_rojo": "#8A1C3B", "flor_de_jamaica": "#7F1734",
    "chile_ancho": "#5E2417",
}
PALETTES["rojos_rampa"] = {  # un solo rojo, de casi negro a casi blanco
    "rojo_05": "#1A0505", "rojo_10": "#330A0A", "rojo_20": "#660F0F", "rojo_30": "#991616",
    "rojo_40": "#CC1D1D", "rojo_50": "#E63232", "rojo_60": "#EE5C5C", "rojo_70": "#F38282",
    "rojo_80": "#F8ABAB", "rojo_90": "#FCD3D3", "rojo_95": "#FEE9E9", "rojo_99": "#FFF8F8",
}

# Todos los amarillos, por tipo.
PALETTES["amarillos_claros"] = {
    "amarillo_palido": "#FFFBE0", "mantequilla_clara": "#FFF8C6", "vainilla_clara": "#FDF5C9",
    "amarillo_nube": "#FFF6B8", "limon_helado": "#FFF59D", "crema_dorada": "#FFF0B3",
    "amarillo_pollito_claro": "#FFEF8F", "amarillo_rayo_de_sol": "#FFEE85",
    "amarillo_pastel_suave": "#FFEBA1", "chicle_amarillo": "#FFEC5C",
    "amarillo_flor_clara": "#FFE97A", "amarillo_arena_clara": "#F7EBB5",
    "amarillo_hueso": "#F5EEC8", "amarillo_champan_claro": "#F3E5AB",
}
PALETTES["amarillos_medios"] = {
    "amarillo_primario": "#FFEF00", "amarillo_limon_medio": "#FFEB3B", "amarillo_banano": "#FFE135",
    "amarillo_pollito": "#FFE066", "amarillo_girasol": "#FFD60A", "amarillo_sol": "#FFDD33",
    "amarillo_maiz_medio": "#FFD93D", "amarillo_brillante": "#FFDB00", "amarillo_cadmio": "#FFF600",
    "amarillo_zinc": "#F8F32B", "amarillo_titanio": "#EEE600", "amarillo_napoles": "#FADA5E",
    "amarillo_mimosa": "#F5DD5D", "amarillo_oro_claro": "#FFD04D", "amarillo_taxi": "#FFCF00",
    "azafran": "#F4C430",
}
PALETTES["amarillos_oscuros"] = {
    "oro_oscuro": "#C99700", "amarillo_dorado_profundo": "#B8860B", "amarillo_miel_oscura": "#B87D00",
    "oro_viejo_oscuro": "#A67B00", "amarillo_whisky": "#A9741E", "amarillo_tabaco": "#A57C1B",
    "amarillo_arena_oscura": "#9E8B3E", "ocre_oscuro": "#9C7A00", "amarillo_bronce": "#8F7A00",
    "amarillo_caqui_oscuro": "#8B8530", "amarillo_ambar_oscuro": "#8B6508", "amarillo_lima_oscuro": "#7D7A18",
    "amarillo_bronce_oscuro": "#7A6A00", "amarillo_cerveza_oscura": "#7B5A0A", "amarillo_sombra": "#5E4B00",
}
PALETTES["amarillos_dorados"] = {  # ámbar, miel, cúrcuma, azafrán
    "durazno_amarillo": "#FFCC80", "ambar_claro": "#FFC107", "yema_de_huevo": "#F9B90F",
    "flan": "#F2C46D", "papaya_amarilla": "#FFB74D", "mostaza_vivo": "#FFB300",
    "amarillo_mandarina": "#FFB000", "amarillo_atardecer": "#FFAA33", "oro_naranja": "#FFA62B",
    "amarillo_cromo": "#FFA700", "azafran_intenso": "#F4A300", "amarillo_calabaza": "#F9A825",
    "miel_dorada": "#E8A317", "curcuma": "#E3A018",
}
PALETTES["amarillos_verdosos"] = {  # limas y chartreuse
    "lima_pastel": "#F0F4C3", "lima_claro": "#E6EE9C", "amarillo_verdoso_claro": "#E8F48C",
    "chartreuse_amarillo": "#DFFF00", "lima_electrica": "#D4FF00", "lima_vivo": "#CDDC39",
    "amarillo_primavera": "#D7E057", "amarillo_limon_verde": "#C7D82F", "amarillo_oliva_claro": "#C2C45A",
    "amarillo_kiwi_claro": "#BEDB39", "amarillo_pasto_seco": "#BDB76B", "amarillo_citron": "#9FA91F",
}
PALETTES["amarillos_grisaceos"] = {  # crema, paja, pergamino
    "crema_pergamino": "#F1E9C9", "amarillo_hueso_viejo": "#E8DFB8", "amarillo_paja": "#E4D96F",
    "amarillo_arena_gris": "#D9CE9B", "amarillo_vintage": "#D8C46A", "amarillo_papiro": "#D4C89A",
    "amarillo_lino_viejo": "#CFC59A", "amarillo_polvo": "#CFC17C", "amarillo_paja_gris": "#CDBE7F",
    "amarillo_mostaza_apagada": "#C2B26B", "amarillo_pergamino_oscuro": "#BBAA6F",
    "amarillo_humo": "#B5AC7F", "amarillo_tabaco_apagado": "#A59A5C",
}
PALETTES["amarillos_electricos"] = {  # neón y digitales
    "marcatextos": "#F7FF3C", "amarillo_plasma": "#FFFA1F", "amarillo_flash": "#FFF700",
    "amarillo_ciber": "#FFF000", "neon_amarillo_laser": "#F5FF00", "amarillo_pixel": "#FFE600",
    "amarillo_led": "#FFEE00", "amarillo_alerta": "#FFDA00", "amarillo_seguridad": "#EED202",
}
PALETTES["amarillos_naturales"] = {
    "plumas_de_canario": "#FFEA3D", "limon_amarillo": "#FDE74C", "diente_de_leon": "#FDD835",
    "narciso": "#F9E04B", "limon_maduro": "#F4E04D", "mimosa_flor": "#F5D547",
    "banana_madura": "#F6D743", "polen": "#F6D746", "pina": "#F9D423", "mantequilla_natural": "#F7DC6F",
    "elote": "#F2D16B", "mango_amarillo": "#FFC72C", "paja_dorada": "#E5C76B",
    "arena_dorada_playa": "#EDC775", "girasol_petalo": "#F7B718", "yema": "#F7B500",
}
PALETTES["amarillos_rampa"] = {  # un solo amarillo, de casi negro a casi blanco
    "amarillo_05": "#1A1600", "amarillo_10": "#332B00", "amarillo_20": "#665600", "amarillo_30": "#998100",
    "amarillo_40": "#CCAC00", "amarillo_50": "#FFD60A", "amarillo_60": "#FFE04D", "amarillo_70": "#FFE980",
    "amarillo_80": "#FFF1A8", "amarillo_90": "#FFF8D1", "amarillo_95": "#FFFBE8", "amarillo_99": "#FFFEF7",
}

# ===== Todos los verdes, por tipo =====
PALETTES["verdes_claros"] = {
    "verde_blanco": "#F3FAF0", "verde_leche": "#E8F5E1", "verde_rocio": "#DCEFD9",
    "verde_menta_suave": "#D3F2DE", "verde_limon_pastel": "#D9F2A3", "verde_pistacho_claro": "#D4EDBC",
    "verde_te_verde": "#CFE0A8", "verde_kiwi_claro": "#C7E58F", "verde_manzana_pastel": "#C5E1A5",
    "verde_salvia_clara": "#C3D7BF", "verde_agua_suave": "#B7F0CF", "verde_primavera_claro": "#B8EFA8",
    "verde_hoja_tierna": "#B2D8A0", "verde_helecho_claro": "#A8D5A2",
}
PALETTES["verdes_medios"] = {
    "verde_lima_medio": "#8BC34A", "verde_bambu": "#8DB255", "verde_manzana_medio": "#7CB342",
    "verde_pepino": "#7DAF5A", "verde_pasto_medio": "#66BB6A", "verde_prado": "#6BBF59",
    "verde_aguacate_medio": "#6B9F3A", "verde_primavera": "#5CD65C", "verde_menta_medio": "#3EB489",
    "verde_hoja": "#4CAF50", "verde_helecho": "#4F9D4F", "verde_selva_medio": "#4A9B5A",
    "verde_trebol_medio": "#43A047", "verde_jade_medio": "#3DB383", "verde_esmeralda_medio": "#2ECC71",
}
PALETTES["verdes_oscuros"] = {
    "verde_laurel": "#2E4A2E", "verde_cazador_oscuro": "#2F4F2F", "verde_musgo_oscuro": "#3B5323",
    "verde_olivo_oscuro": "#3D4A1F", "verde_pantano": "#2B3F2A", "verde_selva_densa": "#1F4D2B",
    "verde_bosque_profundo": "#14532D", "verde_abeto": "#0E3B2E", "verde_esmeralda_oscuro": "#064E3B",
    "verde_botella": "#006A4E", "verde_oscuro_clasico": "#006400", "verde_ingles": "#004225",
    "verde_pino_negro": "#0B2E1A", "verde_noche": "#0A1F14",
}
PALETTES["verdes_amarillentos"] = {
    "verde_lima_neon": "#AEEA00", "verde_ensalada": "#7CB518", "verde_primavera_amarillo": "#8DDB3A",
    "verde_limon_verde": "#B8E62E", "verde_manzana_acida": "#A8D730", "verde_pasto_nuevo": "#9ACD32",
    "verde_brote": "#A6D84A", "verde_uva_verde": "#A3C95E", "verde_pepino_claro": "#9BC26F",
    "verde_matcha": "#9DB66A", "verde_banana_verde": "#C4CF5F", "verde_aguacate_claro": "#B5CC6B",
    "verde_oliva_claro": "#AAB851", "verde_hoja_otonal": "#8A9A2B",
}
PALETTES["verdes_azulados"] = {
    "verde_menta_helado": "#A8E6CF", "verde_cristal": "#7BDFC0", "verde_turquesa_suave": "#6ED6B8",
    "verde_nilo": "#7DC9A6", "verde_agua_vieja": "#8FBFAF", "verde_eucalipto": "#5E9C8B",
    "verde_esmeralda_agua": "#1FBF8F", "verde_laguna_azulada": "#3AAFA9", "verde_lago": "#2A9D8F",
    "verde_oceano_verde": "#1B998B", "verde_pino_azulado": "#1E7F6D", "verde_azulado_oscuro": "#0F766E",
    "verde_profundo_mar": "#0B5D52",
}
PALETTES["verdes_grisaceos"] = {
    "verde_bruma": "#D2DCCB", "verde_niebla": "#C8D3C2", "verde_ceniza": "#B7C4B0",
    "verde_eucalipto_gris": "#8FA79A", "verde_musgo_gris": "#7F8F6B", "verde_oliva_apagado": "#8B8E5A",
    "verde_militar_claro": "#7A8460", "verde_hoja_seca": "#6F7D55", "verde_camuflaje_claro": "#6E7B5F",
    "verde_piedra": "#6B7A66", "verde_lluvia": "#5F7A6C", "verde_pizarra": "#4D5E52",
    "verde_tormenta_verde": "#3F4F46", "verde_carbon": "#2F3A33",
}
PALETTES["verdes_electricos"] = {
    "verde_acido": "#B2FF59", "verde_radiactivo": "#76FF03", "verde_slime": "#64DD17",
    "verde_terminal": "#33FF33", "verde_matrix": "#00FF41", "verde_led": "#00FF66",
    "verde_pantalla": "#00FF7F", "verde_laser": "#00E676", "verde_ciber": "#0FFF95",
    "verde_neon_menta": "#00FFA3",
}
PALETTES["verdes_naturales"] = {
    "pasto_con_rocio": "#7DB45C", "cilantro": "#6AA84F", "rana_verde": "#6BAA3A", "pepino_fresco": "#8FB36A",
    "tomatillo": "#9CBB4B", "limon_mexicano_verde": "#B3C94B", "hoja_de_maiz": "#8BA14B",
    "musgo_de_roca": "#6B8E3D", "jalapeno": "#6B8E23", "chile_serrano": "#5F8F2A", "nopal": "#5F8D4E",
    "hierbabuena": "#4CB782", "brocoli": "#4E8F3A", "albahaca": "#3B7A3B", "helecho_de_bosque": "#3F7F3F",
    "aguacate_fruta": "#568203", "chile_poblano": "#2F5B2A", "espinaca": "#2E5E2F",
}
PALETTES["verdes_rampa"] = {  # un solo verde, de casi negro a casi blanco
    "verde_05": "#03140A", "verde_10": "#072814", "verde_20": "#0E5028", "verde_30": "#167A3C",
    "verde_40": "#1FA350", "verde_50": "#2FC965", "verde_60": "#5BD985", "verde_70": "#85E6A4",
    "verde_80": "#AEF0C1", "verde_90": "#D5F8DF", "verde_95": "#EAFBEF", "verde_99": "#F7FEF9",
}

# ===== Todos los naranjas, por tipo =====
PALETTES["naranjas_claros"] = {
    "naranja_blanco": "#FFF4E8", "naranja_nube": "#FFE5CC", "naranja_crema": "#FFEBD6",
    "naranja_durazno_claro": "#FFE0C2", "naranja_pastel_suave": "#FFD7B0", "naranja_arena_clara": "#F9D5B0",
    "naranja_albaricoque": "#FFD1A9", "melocoton_claro": "#FFCBA4", "naranja_mandarina_clara": "#FFC999",
    "melon_cantalupo": "#FFC38A", "naranja_papaya_clara": "#FFBF80", "naranja_sorbete": "#FFB88A",
    "naranja_coral_claro": "#FFB997", "naranja_pastel": "#FFB347",
}
PALETTES["naranjas_medios"] = {
    "naranja_mango": "#FF9F1C", "naranja_citrico": "#FF9500", "naranja_horizonte": "#FF9B54",
    "naranja_papaya": "#FF9248", "naranja_ambar_medio": "#FFA033", "naranja_albaricoque_medio": "#FBA04F",
    "naranja_vivo": "#FF8C1A", "naranja_toronja": "#FF8E6E", "naranja_mandarina_media": "#FF8A00",
    "naranja_coral_medio": "#FF8A5B", "naranja_zanahoria": "#FF7A1A", "naranja_calabaza_medio": "#FF7518",
    "clementina": "#F28C28", "tangerina": "#F28500",
}
PALETTES["naranjas_oscuros"] = {
    "naranja_whisky": "#B26A1E", "naranja_ambar_oscuro": "#B36A00", "naranja_canela_oscura": "#D2691E",
    "naranja_ladrillo": "#CB6D2E", "naranja_brasa_oscura": "#C14A09", "naranja_quemado_fuerte": "#CC5500",
    "naranja_oxido": "#B7410E", "naranja_tostado": "#B85C1A", "naranja_terracota_oscura": "#B5541C",
    "naranja_barro": "#A85420", "naranja_cobre_oscuro": "#9C4A1A", "naranja_atardecer_oscuro": "#9E3D0F",
    "naranja_siena_quemado": "#8A3F12", "naranja_chocolate": "#7B3A10",
}
PALETTES["naranjas_rojizos"] = {
    "naranja_rojizo_vivo": "#FF5722", "naranja_fuego": "#FF4F0F", "naranja_lava": "#FF5E0E",
    "naranja_coral_rojizo": "#FF6A4D", "naranja_tomate": "#FF6B35", "naranja_rojizo_suave": "#F26B3A",
    "naranja_zorro": "#E8591A", "naranja_chile": "#E0561F", "naranja_rojo_calido": "#E4572E",
    "naranja_ladrillo_vivo": "#D9531E", "naranja_roca_roja": "#C8501F", "naranja_rojo_profundo": "#CC4B1A",
}
PALETTES["naranjas_amarillentos"] = {
    "naranja_durazno_amarillo": "#FFC078", "naranja_limonada": "#FFBF3F", "naranja_mango_amarillo": "#FFB627",
    "naranja_cuerno": "#FFB300", "naranja_ambar": "#FFAE00", "naranja_oro": "#FFA630",
    "naranja_miel": "#F9A620", "naranja_azafran": "#F5A623", "naranja_calabaza_amarilla": "#F4A100",
    "naranja_yema": "#F8B500", "naranja_caramelo": "#E69F00",
}
PALETTES["naranjas_grisaceos"] = {
    "naranja_pergamino": "#EACBA8", "naranja_polvo": "#E3BFA0", "naranja_arena": "#E0B48A",
    "naranja_barro_claro": "#D9A679", "naranja_vintage": "#D69A66", "naranja_ceniza_calida": "#C4A58E",
    "adobe": "#C07F5A", "naranja_terracota_apagada": "#C98363", "naranja_cuero": "#B8794A",
    "naranja_teja_apagada": "#B87052", "naranja_arcilla_gris": "#A88068", "naranja_cobre_apagado": "#A8704E",
    "naranja_humo": "#9C7A66",
}
PALETTES["naranjas_electricos"] = {
    "naranja_highlighter": "#FFA21F", "naranja_pixel": "#FF9F0A", "naranja_alerta": "#FF9100",
    "naranja_flash": "#FF8F00", "naranja_ciber": "#FF8A00", "naranja_led": "#FF7A00",
    "naranja_seguridad": "#FF7900", "neon_naranja_laser": "#FF6700", "naranja_plasma": "#FF5F00",
}
PALETTES["naranjas_naturales"] = {
    "albaricoque": "#FBCEB1", "durazno_pulpa": "#FFAB76", "mango_maduro": "#FFB02E",
    "mandarina_fruta": "#F9A03F", "cempasuchil_petalo": "#FF9A1F", "fogata_llama": "#FF8A1F",
    "papaya_pulpa": "#FF8F52", "mariposa_monarca": "#F28C1B", "calabaza_pulpa": "#E8892B",
    "hoja_de_otono_naranja": "#E9852D", "coral_de_mar": "#F4845F", "zanahoria_natural": "#ED7F10",
    "tigre_pelaje": "#E97B24", "ambar_resina": "#D98A1F", "camote": "#D9802B", "pelaje_de_zorro": "#CF6A2E",
}
PALETTES["naranjas_rampa"] = {  # un solo naranja, de casi negro a casi blanco
    "naranja_05": "#1A0A00", "naranja_10": "#331500", "naranja_20": "#662A00", "naranja_30": "#994000",
    "naranja_40": "#CC5500", "naranja_50": "#FF7A00", "naranja_60": "#FF994D", "naranja_70": "#FFB380",
    "naranja_80": "#FFCCA8", "naranja_90": "#FFE5D1", "naranja_95": "#FFF2E8", "naranja_99": "#FFFAF5",
}

# ===== Todos los negros =====
PALETTES["negros_tintados"] = {  # negros con un toque de color
    "negro_azulado": "#0A0F1A", "negro_marino": "#070B14", "negro_frio": "#0F1214",
    "negro_petroleo": "#071418", "negro_verdoso": "#0A140F", "negro_bosque": "#07100B",
    "negro_calido": "#161412", "negro_cafe": "#14100C", "negro_rojizo": "#1A0A0A",
    "negro_vino": "#14070B", "negro_morado": "#120A1A", "negro_violeta": "#0D0716",
}
PALETTES["negros_materiales"] = {
    "azabache": "#0A0A0A", "tinta_china": "#0E0E12", "cuervo": "#101018", "noche_cerrada": "#0A0A14",
    "obsidiana_negra": "#0B0B10", "regaliz": "#120C0C", "petroleo_crudo": "#14181A", "cuero_negro": "#181410",
    "ebano_negro": "#1B1612", "carbon": "#1C1C1C", "hollin": "#1E1E20", "pizarra_negra": "#22282C",
    "grafito_negro": "#25252A", "basalto_negro": "#2A2A2E", "asfalto": "#2B2B2D",
}
PALETTES["negros_rampa"] = {  # del negro puro al casi negro
    "negro_00": "#000000", "negro_02": "#050505", "negro_04": "#0A0A0A", "negro_06": "#0F0F0F",
    "negro_08": "#141414", "negro_10": "#1A1A1A", "negro_12": "#1F1F1F", "negro_14": "#242424",
    "negro_16": "#292929", "negro_18": "#2E2E2E",
}

# ===== Todos los grises, por tipo =====
PALETTES["grises_claros"] = {
    "gris_nieve": "#F9F9F9", "gris_algodon": "#F1F1F1", "gris_papel_claro": "#ECECEC",
    "gris_nube": "#E6E6E6", "gris_alabastro_claro": "#E0E0E0", "gris_gainsboro": "#DCDCDC",
    "gris_cielo_nublado": "#D8D8D8", "gris_plata_clara": "#D2D2D2", "gris_perla_clara": "#CDCDCD",
    "gris_ceniza_clara": "#C8C8C8", "gris_niebla_clara": "#C3C3C3", "gris_plata_media": "#BEBEBE",
    "gris_pizarra_claro": "#B9B9B9",
}
PALETTES["grises_medios"] = {
    "gris_acero_medio": "#B2B2B2", "gris_humo_medio": "#A9A9A9", "gris_piedra_clara": "#A0A0A0",
    "gris_cemento_claro": "#979797", "gris_neutro": "#8F8F8F", "gris_medio_puro": "#808080",
    "gris_concreto": "#777777", "gris_peltre_medio": "#6E6E6E", "gris_roca": "#666666",
    "gris_pizarra_medio": "#5E5E5E", "gris_tormenta_medio": "#575757", "gris_plomo_medio": "#505050",
}
PALETTES["grises_oscuros"] = {
    "gris_grafito_oscuro": "#4A4A4A", "gris_carbon_medio": "#434343", "gris_asfalto_claro": "#3D3D3D",
    "gris_hierro": "#363636", "gris_carbon_oscuro": "#303030", "gris_hollin": "#2B2B2B",
    "gris_noche": "#262626", "gris_pizarra_oscuro": "#222222", "gris_casi_negro": "#1E1E1E",
    "gris_tinta": "#1A1A1A", "gris_obsidiana": "#161616", "gris_abismo": "#121212",
}
PALETTES["grises_beige"] = {  # grises cálidos
    "gris_arena": "#E7E2DA", "gris_hueso": "#DDD6CB", "gris_lino": "#D3CBBE", "gris_trigo": "#C9BFAF",
    "gris_piedra_calida": "#BDB2A2", "gris_barro_claro": "#B0A494", "gris_tierra_gris": "#A2968A",
    "gris_cafe_claro": "#968A7E", "gris_nogal": "#8A7E72", "gris_mocca": "#7E7266", "gris_cacao": "#6F6459",
    "gris_castano": "#60564D", "gris_chocolate_gris": "#4F4640", "gris_tronco": "#40382F",
}
PALETTES["grises_azulados"] = {  # grises fríos
    "gris_hielo": "#E8EDF2", "gris_cielo_frio": "#DCE3EA", "gris_acero_claro": "#CBD3DC",
    "gris_niebla_azul": "#BAC4CF", "gris_plomo_azul": "#A7B3C0", "gris_pizarra_azul": "#94A1B0",
    "gris_tormenta_azul": "#818F9F", "gris_acero_azul": "#6F7D8D", "gris_lluvia_azul": "#5E6C7C",
    "gris_azul_profundo": "#4E5B6B", "gris_noche_azul": "#3E4A59", "gris_mar_gris": "#2F3A47",
    "gris_antracita": "#293133", "gris_medianoche": "#1F2833",
}
PALETTES["grises_verdosos"] = {
    "gris_menta": "#DCE5DF", "gris_salvia": "#D5DBD3", "gris_eucalipto": "#C0C9C0", "gris_musgo_claro": "#ABB5AB",
    "gris_jade": "#A6B5AB", "gris_oliva_claro": "#979F93", "gris_bosque_gris": "#838C82", "gris_pino": "#6F786F",
    "gris_helecho_gris": "#5C655C", "gris_pantano": "#4A524A", "gris_hoja_oscura": "#3A413A", "gris_alga": "#2B312B",
}
PALETTES["grises_rosados"] = {  # grises con tinte rosa o morado
    "gris_perla_rosa": "#EAE3E4", "gris_rosa_claro": "#DCD1D3", "gris_malva_claro": "#CEC1C4",
    "gris_cuarzo": "#BFB1B5", "gris_lavanda": "#B9B3C4", "gris_rosa_polvo": "#B0A1A6",
    "gris_cenizas_rosa": "#9D8C92", "gris_ciruela": "#8F8296", "gris_violeta_gris": "#7C7086",
    "gris_vino_gris": "#6A555C", "gris_uva_gris": "#685D72", "gris_berenjena_gris": "#554B5E",
}
PALETTES["grises_naturales"] = {
    "gaviota": "#C9CCCF", "cielo_gris": "#C1C6CA", "mica": "#B8BCC0", "nube_de_lluvia": "#B4B8BC",
    "tiza_gris": "#DAD9D4", "guijarro": "#A8A59C", "paloma": "#A9ACAF", "piedra_de_rio": "#9A9A94",
    "cemento": "#9B9B9B", "humo_de_lena": "#8E8E8E", "elefante": "#8C8C88", "concreto_mojado": "#7C7C7C",
    "lobo": "#76797C", "rinoceronte": "#6D6F6F", "ceniza_volcanica": "#6B6B6B", "pizarra_natural": "#5A6068",
}
PALETTES["grises_rampa"] = {  # del negro al blanco en 17 pasos
    "gris_00": "#000000", "gris_10": "#101010", "gris_20": "#202020", "gris_30": "#303030",
    "gris_40": "#404040", "gris_50": "#505050", "gris_60": "#606060", "gris_70": "#707070",
    "gris_80": "#808080", "gris_90": "#909090", "gris_a0": "#A0A0A0", "gris_b0": "#B0B0B0",
    "gris_c0": "#C0C0C0", "gris_d0": "#D0D0D0", "gris_e0": "#E0E0E0", "gris_f0": "#F0F0F0",
    "gris_ff": "#FFFFFF",
}

# ===== Todos los blancos =====
PALETTES["blancos_tintados"] = {  # blancos con un toque de color
    "blanco_puro": "#FFFFFF", "blanco_calido": "#FFFBF5", "blanco_crema": "#FFFDF7",
    "blanco_amarillento": "#FFFEF0", "blanco_durazno": "#FFF8F2", "blanco_rosado": "#FFF5F7",
    "blanco_hueso_tintado": "#FAF7F0", "blanco_gris": "#F7F7F5", "blanco_lila": "#F8F5FF",
    "blanco_verdoso": "#F4FBF6", "blanco_menta": "#F3FCF8", "blanco_cielo": "#F2FAFF",
    "blanco_frio": "#F5F9FF", "blanco_azulado": "#F0F6FF",
}
PALETTES["blancos_materiales"] = {
    "leche": "#FEFEFA", "sal": "#FCFCFA", "azucar": "#FDFDFB", "nieve_pura": "#FFFAFA",
    "algodon_blanco": "#FBFBF8", "clara_de_huevo": "#FBFAF2", "papel": "#FAFAF7", "arroz": "#FAF8F1",
    "perla_blanca": "#F8F6F0", "coco_rallado": "#F8F4EA", "harina": "#F7F3E8", "porcelana_blanca": "#F6F4F0",
    "hueso_blanco": "#F5F1E6", "nube_blanca": "#F5F7FA", "cal": "#F4F4EE", "cera": "#F3EDDC",
    "almendra_blanca": "#F1E8D8", "espuma_blanca": "#F0F5F7", "yeso": "#EFEFE8", "marfil_puro": "#FFFFF0",
}
PALETTES["blancos_rampa"] = {  # del blanco puro al blanco humo
    "blanco_100": "#FFFFFF", "blanco_99": "#FCFCFC", "blanco_98": "#FAFAFA", "blanco_97": "#F7F7F7",
    "blanco_96": "#F5F5F5", "blanco_95": "#F2F2F2", "blanco_94": "#F0F0F0", "blanco_93": "#EDEDED",
    "blanco_92": "#EBEBEB", "blanco_91": "#E8E8E8", "blanco_90": "#E6E6E6", "blanco_89": "#E3E3E3",
}

# ===== Más azules claros y verdes oscuros =====
PALETTES["azules_claros_extra"] = {
    "azul_polar": "#E6F4FB", "azul_ventisca": "#EAF3F9", "azul_escarcha": "#E2F0FA",
    "azul_rocio": "#D8EAF6", "azul_perla": "#D3E3F0", "azul_lavanda_muy_claro": "#CFD8F5",
    "azul_vidrio": "#CBE9F5", "azul_lavado": "#D1E8F7", "cielo_de_invierno": "#C5E3F5",
    "azul_pizarra_muy_claro": "#C2CFDB", "azul_bruma": "#C6DBEA", "azul_porcelana_clara": "#BED8E8",
    "azul_algodon_de_azucar": "#BFE3FF", "azul_nube_de_tarde": "#BDD5EA", "azul_celeste_pastel": "#B5DEFF",
    "cielo_de_manana": "#B8E2FF", "azul_cristal_claro": "#B2EBF2", "azul_hielo_marino": "#B3E0F2",
    "azul_bebe_suave": "#A9D6F2", "azul_rio_claro": "#A9CDE0", "azul_agua_clara": "#A8E0F0",
    "azul_aqua_claro": "#A6EEF5", "cielo_de_primavera": "#A5DCFF", "azul_caramelo_claro": "#96D8F8",
    "azul_ola_suave": "#9FD9EA", "azul_piscina_clara": "#9EE7F5", "azul_lago_claro": "#9CCDE8",
    "azul_jeans_lavado": "#9DB9D6", "azul_nino": "#9AD0F5", "cielo_de_verano": "#8FD3FE",
    "azul_chicle_claro": "#8EDBFF",
}
PALETTES["verdes_oscuros_extra"] = {
    "verde_noche_cerrada": "#04170F", "verde_abismo_oscuro": "#07201A", "verde_cuervo": "#12261C",
    "verde_tinta": "#0E2A1F", "verde_pino_nocturno": "#0D2F23", "verde_sombra_de_bosque": "#16301F",
    "verde_bosque_noche": "#0F3325", "verde_manto": "#243B2E", "verde_alga_oscura": "#1E3B2C",
    "verde_carruaje": "#1F3D2B", "verde_pantano_profundo": "#25301C", "verde_hoja_de_te": "#2B3F26",
    "verde_musgo_nocturno": "#1A3A24", "verde_selva_profunda": "#123D2B", "verde_olivo_nocturno": "#2F3E1E",
    "verde_nogal": "#2E3D20", "verde_corteza_verde": "#33402A", "verde_militar_oscuro": "#3C4F2A",
    "verde_laurel_oscuro": "#2A4A32", "verde_eucalipto_oscuro": "#2D4A3E", "verde_cuero_verde": "#2F4A38",
    "verde_lluvia_oscura": "#2C4A40", "verde_cipres": "#1B4332", "verde_pino_alpino": "#14452F",
    "verde_hoja_oscura_2": "#1E4D2F", "verde_billar": "#1B4D3E", "verde_helecho_oscuro": "#1C4A2A",
    "verde_trebol_oscuro": "#1F5A2E", "verde_ingles_profundo": "#003D26", "verde_esmeralda_noche": "#05402E",
    "verde_azulado_noche": "#0A3C3A", "verde_marino_oscuro": "#0A4A3A", "verde_jade_oscuro": "#0E4F3D",
    "verde_petroleo": "#0F4C4A", "verde_agua_profunda": "#0B4B47",
}

# ===== Lima y violeta =====
PALETTES["lima_claros"] = {
    "lima_claro_1": "#F9FDE7", "lima_claro_2": "#F7FCD9", "lima_claro_3": "#F4FBCB",
    "lima_claro_4": "#F2FABD", "lima_claro_5": "#F0F8AF", "lima_claro_6": "#EFF7A1",
    "lima_claro_7": "#EEF692", "lima_claro_8": "#EEF584",
}
PALETTES["lima_medios"] = {
    "lima_medio_1": "#DAF17E", "lima_medio_2": "#D2EF6C", "lima_medio_3": "#CAED5A",
    "lima_medio_4": "#C1EB47", "lima_medio_5": "#B7E935", "lima_medio_6": "#ADE723",
    "lima_medio_7": "#9FDC18", "lima_medio_8": "#91CF17",
}
PALETTES["lima_oscuros"] = {
    "lima_oscuro_1": "#89B620", "lima_oscuro_2": "#79A51D", "lima_oscuro_3": "#6A931A",
    "lima_oscuro_4": "#5C8217", "lima_oscuro_5": "#4E7114", "lima_oscuro_6": "#405F11",
    "lima_oscuro_7": "#334E0E", "lima_oscuro_8": "#273D0B",
}
PALETTES["lima_neon"] = {
    "lima_neon_1": "#CCFF00", "lima_neon_2": "#BFFF00", "lima_neon_3": "#B2FF00",
    "lima_neon_4": "#A8FF1A", "lima_neon_5": "#9EFF33", "lima_neon_6": "#C6FF3D",
    "lima_neon_7": "#D4FF4D", "lima_neon_8": "#DFFF66",
}
PALETTES["lima_naturales"] = {
    "limon_verde": "#C5E03B", "lima_fruta": "#A8D524", "kiwi_pulpa": "#9CCB3B",
    "manzana_verde_acida": "#A4C639", "pepino_claro": "#B5D58A", "brote_tierno": "#B8E05C",
    "hoja_de_primavera": "#9ACD32", "lima_citrica": "#BADA3E", "pasto_joven": "#8DC63F",
    "lima_jugo": "#C9E265", "menta_lima": "#C2E88A", "lima_pastel_suave": "#DDF29A",
}
PALETTES["lima_rampa"] = {
    "lima_5": "#0D1104", "lima_11": "#212909", "lima_16": "#35420D", "lima_22": "#495C10",
    "lima_28": "#5E7712", "lima_33": "#739314", "lima_39": "#89B014", "lima_44": "#9FCE14",
    "lima_50": "#B6EC13", "lima_56": "#BCEB31", "lima_61": "#C4EB4F", "lima_67": "#CBEB6C",
    "lima_72": "#D3ED88", "lima_78": "#DCEFA3", "lima_84": "#E5F2BD", "lima_89": "#EEF6D6",
    "lima_95": "#F8FBEE",
}
PALETTES["violeta_claros"] = {
    "violeta_claro_1": "#F5EDFD", "violeta_claro_2": "#EEDFFB", "violeta_claro_3": "#E7D1FA",
    "violeta_claro_4": "#E1C3F8", "violeta_claro_5": "#DBB6F7", "violeta_claro_6": "#D6A8F5",
    "violeta_claro_7": "#D19AF4", "violeta_claro_8": "#CD8CF2",
}
PALETTES["violeta_medios"] = {
    "violeta_medio_1": "#B486EA", "violeta_medio_2": "#AB74E7", "violeta_medio_3": "#A163E3",
    "violeta_medio_4": "#9852E0", "violeta_medio_5": "#9040DD", "violeta_medio_6": "#872FDA",
    "violeta_medio_7": "#7E25D0", "violeta_medio_8": "#7822C3",
}
PALETTES["violeta_oscuros"] = {
    "violeta_oscuro_1": "#6625B1", "violeta_oscuro_2": "#5C22A0", "violeta_oscuro_3": "#511E8F",
    "violeta_oscuro_4": "#461B7E", "violeta_oscuro_5": "#3C176D", "violeta_oscuro_6": "#32145D",
    "violeta_oscuro_7": "#29104C", "violeta_oscuro_8": "#1F0C3B",
}
PALETTES["violeta_neon"] = {
    "violeta_neon_1": "#8F00FF", "violeta_neon_2": "#9B30FF", "violeta_neon_3": "#A64DFF",
    "violeta_neon_4": "#B266FF", "violeta_neon_5": "#7F00FF", "violeta_neon_6": "#6F1AFF",
    "violeta_neon_7": "#BF80FF", "violeta_neon_8": "#7A1FFF",
}
PALETTES["violeta_naturales"] = {
    "violeta_africana": "#7B5EA7", "violeta_flor": "#8B5FBF", "iris_violeta": "#5D3FD3",
    "campanilla": "#7F6FD0", "jacaranda": "#9370DB", "amatista_violeta": "#9966CC",
    "uva_violeta": "#6F2DA8", "lavanda_violeta": "#B57EDC", "brezo_violeta": "#9C6BC4",
    "ciruela_violeta": "#5B2C83", "crepusculo_violeta": "#6A4C93", "glicina_violeta": "#C9A0DC",
}
PALETTES["violeta_rampa"] = {
    "violeta_5": "#0A0510", "violeta_11": "#190B27", "violeta_16": "#28103F",
    "violeta_22": "#361458", "violeta_28": "#451872", "violeta_33": "#541B8C",
    "violeta_39": "#621EA7", "violeta_44": "#711FC3", "violeta_50": "#7F20DF",
    "violeta_56": "#8E3CE0", "violeta_61": "#9D58E1", "violeta_67": "#AB73E4",
    "violeta_72": "#BA8DE7", "violeta_78": "#C9A7EB", "violeta_84": "#D7C0EF",
    "violeta_89": "#E6D8F4", "violeta_95": "#F5EFFA",
}

# ---------- LIMAS y VIOLETAS ----------
PALETTES["limas_claras"] = {
    "lima_merengue": "#F7FBD0", "lima_leche": "#F1F8C4", "lima_helado": "#ECF7B5", "lima_pastel_suave": "#E8F5A8",
    "lima_brisa": "#E3F59B", "lima_sorbete": "#DDF38C", "lima_cristal": "#D8F27F", "lima_primavera": "#D2F074",
    "lima_menta_clara": "#CDF3A0", "lima_algodon": "#EAF6C8", "lima_limonada": "#E4F287", "lima_rocio": "#DFF0A8",
}
PALETTES["limas_medias"] = {
    "lima_fresca": "#C6EE5E", "lima_jugosa": "#BDEA48", "lima_citrica": "#B5E636", "lima_chartreuse_suave": "#AEE02A",
    "lima_vibrante": "#A7E22E", "lima_hoja_nueva": "#9ED83A", "lima_manzana_verde": "#98D42C", "lima_persa": "#92CE2B",
    "lima_kiwi": "#8FC93A", "lima_pasto_joven": "#86C232", "lima_tropical": "#7FBF2A", "lima_brote": "#A4D65E",
}
PALETTES["limas_oscuras"] = {
    "lima_olivo": "#7A9A1E", "lima_musgo_vivo": "#6E8E1C", "lima_helecho": "#648418", "lima_aguacate": "#5A7A16",
    "lima_selva_seca": "#527012", "lima_pino_lima": "#486510", "lima_oliva_profunda": "#40590E", "lima_hoja_vieja": "#38500C",
    "lima_bosque_citrico": "#30460B", "lima_cuero_verde": "#2A3D0A", "lima_noche": "#223208", "lima_sombra": "#1B2A07",
}
PALETTES["limas_amarillentas"] = {
    "lima_limon": "#E6F23A", "lima_chartreuse_amarillo": "#DFFF00", "lima_citronela": "#D4E81E", "lima_maiz_verde": "#CEDC3A",
    "lima_mostaza_fresca": "#C8D628", "lima_pera": "#D1E231", "lima_vaso_de_agua": "#C9E255", "lima_flor_de_lima": "#E9EE6A",
}
PALETTES["limas_verdosas"] = {
    "lima_menta_verde": "#8FE388", "lima_pistache": "#93C572", "lima_jade_lima": "#7FD66A", "lima_esmeralda_clara": "#6EDC7A",
    "lima_hoja_de_te": "#86C45A", "lima_aloe": "#7DB85A", "lima_pepino": "#9BCF6B", "lima_ensalada": "#76C043",
}
PALETTES["limas_grisaceas"] = {
    "lima_salvia_clara": "#D5DBB0", "lima_bruma": "#C8CFA0", "lima_ceniza_verde": "#B7BE92", "lima_hierba_seca": "#A4AB80",
    "lima_polvo": "#939A72", "lima_te_verde": "#848B65", "lima_piedra_musgo": "#737A58", "lima_pizarra_olivo": "#626948",
}
PALETTES["limas_electricas"] = {
    "neon_lima_toxico": "#CCFF00", "neon_lima_acido": "#B2FF00", "neon_lima_laser": "#A0FF00", "neon_lima_radiactivo": "#8CFF00",
    "neon_lima_pixel": "#B8FF2E", "neon_lima_resaltador": "#DDFF33", "neon_lima_slime": "#9FFF3F", "neon_lima_cyber": "#C2FF5C",
}
PALETTES["limas_naturales"] = {
    "limon_verde": "#B5D334", "lima_persa_fruta": "#A6C93A", "kiwi_pulpa": "#8EE53F", "kiwi_cascara": "#7A6A3A",
    "manzana_granny": "#A8D34A", "uva_verde": "#BFD86A", "pasto_de_primavera": "#8FD14F", "hoja_de_menta": "#9BE070",
    "pepino_pulpa": "#C7E39A", "chile_serrano_claro": "#9ACD32", "nopal_tierno": "#7FB83A", "alga_clara": "#A8C94E",
}
PALETTES["limas_rampa"] = {}
PALETTES["violetas_claros"] = {
    "violeta_algodon": "#F3EAFD", "violeta_merengue": "#EDE0FB", "violeta_helado": "#E6D4FA", "violeta_nube_clara": "#DFC8F8",
    "violeta_petalo": "#D8BCF6", "violeta_pastel_vivo": "#D0B0F4", "violeta_iris_claro": "#C8A4F2", "violeta_ensueno": "#C09AF0",
    "violeta_cielo_claro": "#D6CCF8", "violeta_perla": "#E2D8F4", "violeta_hielo": "#E9E3FA", "violeta_bruma_rosa": "#E6D2F6",
}
PALETTES["violetas_medios"] = {
    "violeta_amatista_viva": "#B388EB", "violeta_lila_fuerte": "#A978E6", "violeta_orquidea_media": "#A06CE0",
    "violeta_glicina_fuerte": "#9A63DC", "violeta_clasico": "#8F55D6", "violeta_jacaranda": "#8A5BD0",
    "violeta_iris": "#7F4FCB", "violeta_real_medio": "#7B48C4", "violeta_ultra": "#7440BD", "violeta_campanilla": "#9370DB",
    "violeta_azulado_medio": "#7C6BE0", "violeta_lavanda_fuerte": "#9F8CE8",
}
PALETTES["violetas_oscuros"] = {
    "violeta_ciruela": "#5E2D96", "violeta_uva": "#552A88", "violeta_noche_real": "#4B2579", "violeta_profundo": "#42216B",
    "violeta_berenjena": "#391C5E", "violeta_medianoche": "#301852", "violeta_tinta": "#281346", "violeta_abismo": "#210F3A",
    "violeta_sombra": "#1A0C2E", "violeta_carbon": "#150A26", "violeta_vino_oscuro": "#3B1A55", "violeta_galaxia": "#2D1B5A",
}
PALETTES["violetas_rosados"] = {
    "violeta_orquidea_rosa": "#C86DD7", "violeta_fucsia_suave": "#BD5CD0", "violeta_magenta_violeta": "#B24BCB",
    "violeta_chicle": "#E39AF0", "violeta_malva_rosa": "#D8A0E6", "violeta_peonia": "#CF7FE0", "violeta_ciclamen": "#B040C0",
    "violeta_flor_de_loto": "#E6B0F0",
}
PALETTES["violetas_azulados"] = {
    "violeta_periwinkle": "#8E8AF0", "violeta_iris_azul": "#7A74EE", "violeta_ultramar": "#6A5FE8", "violeta_azul_real": "#5B4FDC",
    "violeta_indigo_claro": "#6F5CD6", "violeta_indigo": "#5A44C8", "violeta_pensamiento": "#6A4FB5", "violeta_tormenta_azul": "#4B3FB0",
}
PALETTES["violetas_grisaceos"] = {
    "violeta_niebla": "#E4DEED", "violeta_ceniza": "#D2C8E0", "violeta_polvo_lila": "#BFB2D2", "violeta_peltre_claro": "#A99BC0",
    "violeta_humo": "#9487AC", "violeta_pizarra": "#7E7296", "violeta_piedra": "#6A5F82", "violeta_grafito": "#554B6B",
}
PALETTES["violetas_electricos"] = {
    "neon_violeta_laser": "#9D00FF", "neon_violeta_ultra": "#8A2BFF", "neon_violeta_plasma": "#A64DFF", "neon_violeta_synthwave": "#B14AED",
    "neon_violeta_cyber": "#7F00FF", "neon_violeta_luz_negra": "#6F1FFF", "neon_violeta_arcade": "#BF3FFF", "neon_violeta_glitch": "#C56CFF",
}
PALETTES["violetas_naturales"] = {
    "lavanda_flor": "#B497D6", "lavanda_campo": "#9B7FC8", "jacaranda_flor": "#8E6BBF", "glicina_flor": "#B79ADB",
    "iris_flor": "#6A4BA8", "violeta_africana": "#7B52AB", "berenjena_piel": "#3D2457", "uva_morada": "#5B2E78",
    "col_morada": "#7A3F8F", "betabel_violeta": "#6B2A5E", "mora_azul": "#4A3A7A", "amatista_cristal": "#9B6FD0",
}
PALETTES["violetas_rampa"] = {}

def _build_ramp(base_hex, prefix, n=17):
    import colorsys
    r, g, b = (int(base_hex[i:i+2], 16) / 255 for i in (1, 3, 5))
    h, _, sat = colorsys.rgb_to_hls(r, g, b)[0], 0, colorsys.rgb_to_hls(r, g, b)[2]
    out = {}
    for i in range(n):
        l = 0.05 + 0.90 * i / (n - 1)
        s_ = sat * (0.55 + 0.45 * (1 - abs(l - 0.5) * 1.2))
        rr, gg, bb = colorsys.hls_to_rgb(h, l, max(0.0, min(1.0, s_)))
        out[f"{prefix}_{int(round(100 * i / (n - 1)))}"] = "#%02X%02X%02X" % (round(rr*255), round(gg*255), round(bb*255))
    return out
PALETTES["limas_rampa"] = _build_ramp("#A7E22E", "lima", 17)
PALETTES["violetas_rampa"] = _build_ramp("#8F55D6", "violeta", 17)


PALETTES["morados_eclipse"] = {
    "morado_eclipse": "#18075E", "eclipse_luna": "#010104", "eclipse_noche": "#030126", "eclipse_violeta_oscuro": "#0B013E",
    "eclipse_indigo_profundo": "#281181", "eclipse_indigo_vivo": "#3B1FB0", "eclipse_violeta_electrico": "#5C31F5",
    "eclipse_lavanda_neon": "#AA6EF9", "eclipse_destello": "#F9E2FC",
}

PALETTES["carmesies"] = {
    "carmesi": "#DC143C", "carmesi_claro": "#EE4B6A", "carmesi_pastel": "#F6A0B1", "carmesi_rosado": "#E8355F",
    "carmesi_vivo": "#E60F3C", "carmesi_profundo": "#B3112F", "carmesi_oscuro": "#8C0D26", "carmesi_vino": "#6A0A22",
    "carmesi_noche": "#44071A", "carmesi_sombra": "#2A0510", "carmesi_terciopelo": "#9E1030", "carmesi_brillo": "#FF5A78",
}

PALETTES["rojos_eclipse"] = {
    "rojo_eclipse": "#8A0F1E", "rojo_eclipse_luna": "#0A0103", "rojo_eclipse_noche": "#1C0309", "rojo_eclipse_sombra": "#3A0611",
    "rojo_eclipse_vino": "#5E0A18", "rojo_eclipse_sangre": "#B3122A", "rojo_eclipse_brasa": "#D9262E",
    "rojo_eclipse_corona": "#FF4A3D", "rojo_eclipse_destello": "#FFB09A", "rojo_eclipse_diamante": "#FFE9E2",
}

PALETTES["azules_eclipse"] = {
    "azul_eclipse": "#0E1F5C", "azul_eclipse_luna": "#010207", "azul_eclipse_noche": "#030818", "azul_eclipse_sombra": "#071033",
    "azul_eclipse_profundo": "#0A1747", "azul_eclipse_indigo": "#1A2C8F", "azul_eclipse_vivo": "#2C4FE0",
    "azul_eclipse_corona": "#4F8CFF", "azul_eclipse_destello": "#9CC8FF", "azul_eclipse_diamante": "#E6F2FF",
}

PALETTES["amarillos_eclipse"] = {
    "amarillo_eclipse": "#D9A100", "amarillo_eclipse_luna": "#070400", "amarillo_eclipse_noche": "#120A00", "amarillo_eclipse_sombra": "#2A1A00",
    "amarillo_eclipse_ambar": "#5C3D00", "amarillo_eclipse_oro_viejo": "#8F6200", "amarillo_eclipse_oro": "#F0B400",
    "amarillo_eclipse_corona": "#FFD24A", "amarillo_eclipse_destello": "#FFEB9C", "amarillo_eclipse_diamante": "#FFFBE6",
}

PALETTES["verdes_eclipse"] = {
    "verde_eclipse": "#0B4A2E",
    "verde_eclipse_luna": "#010402",
    "verde_eclipse_noche": "#031208",
    "verde_eclipse_sombra": "#06241A",
    "verde_eclipse_profundo": "#0A3A24",
    "verde_eclipse_esmeralda": "#12804F",
    "verde_eclipse_vivo": "#1FBF6E",
    "verde_eclipse_corona": "#5CF0A0",
    "verde_eclipse_destello": "#B6FFD6",
    "verde_eclipse_diamante": "#EAFFF3",
}
PALETTES["naranjas_eclipse"] = {
    "naranja_eclipse": "#C2410C",
    "naranja_eclipse_luna": "#070200",
    "naranja_eclipse_noche": "#170600",
    "naranja_eclipse_sombra": "#331200",
    "naranja_eclipse_oscuro": "#6A2305",
    "naranja_eclipse_brasa": "#E8590C",
    "naranja_eclipse_vivo": "#FF7A1A",
    "naranja_eclipse_corona": "#FFA64D",
    "naranja_eclipse_destello": "#FFD0A0",
    "naranja_eclipse_diamante": "#FFF1E3",
}
PALETTES["negros_eclipse"] = {
    "negro_eclipse": "#0A0A0F",
    "negro_eclipse_luna": "#000000",
    "negro_eclipse_noche": "#050507",
    "negro_eclipse_carbon": "#101015",
    "negro_eclipse_grafito": "#1C1C24",
    "negro_eclipse_ceniza": "#2E2E38",
    "negro_eclipse_humo": "#4A4A58",
    "negro_eclipse_corona": "#787888",
    "negro_eclipse_destello": "#B4B4C4",
    "negro_eclipse_diamante": "#F0F0F8",
}
PALETTES["blancos_eclipse"] = {
    "blanco_eclipse": "#F2F2F8",
    "blanco_eclipse_diamante": "#FFFFFF",
    "blanco_eclipse_perla": "#E6E6F0",
    "blanco_eclipse_plata": "#CFCFDD",
    "blanco_eclipse_niebla": "#B4B4C6",
    "blanco_eclipse_acero": "#8E8EA2",
    "blanco_eclipse_ceniza": "#6A6A80",
    "blanco_eclipse_grafito": "#44445A",
    "blanco_eclipse_sombra": "#22222E",
    "blanco_eclipse_noche": "#0E0E16",
}

PALETTES["rojos_galacticos"] = {
    "rojo_galactico": "#B01238",
    "rojo_galactico_abismo": "#12020A",
    "rojo_galactico_vacio": "#2A0514",
    "rojo_galactico_nebulosa_oscura": "#4A0A26",
    "rojo_galactico_profundo": "#800F30",
    "rojo_galactico_cosmico": "#E0204A",
    "rojo_galactico_estelar": "#FF3D8B",
    "rojo_galactico_nacarado": "#FF7AA8",
    "rojo_galactico_brillo": "#FFB3CC",
    "rojo_galactico_destello": "#FFE6EE",
}
PALETTES["azules_galacticos"] = {
    "azul_galactico": "#1E4FE0",
    "azul_galactico_abismo": "#020616",
    "azul_galactico_vacio": "#050E36",
    "azul_galactico_nebulosa_oscura": "#0A1A6A",
    "azul_galactico_profundo": "#123099",
    "azul_galactico_cosmico": "#2E78FF",
    "azul_galactico_estelar": "#00C2FF",
    "azul_galactico_nacarado": "#6FD8FF",
    "azul_galactico_brillo": "#A9ECFF",
    "azul_galactico_destello": "#E6FAFF",
}
PALETTES["blancos_galacticos"] = {
    "blanco_galactico": "#E8EAF6",
    "blanco_galactico_abismo": "#14141F",
    "blanco_galactico_vacio": "#3A3A50",
    "blanco_galactico_nebulosa_oscura": "#6A6F95",
    "blanco_galactico_profundo": "#9AA0C0",
    "blanco_galactico_cosmico": "#C9CDE6",
    "blanco_galactico_estelar": "#F0D0F0",
    "blanco_galactico_nacarado": "#D6F0FF",
    "blanco_galactico_brillo": "#FFFFFF",
    "blanco_galactico_destello": "#FFF8FF",
}
PALETTES["negros_galacticos"] = {
    "negro_galactico": "#0A0A12",
    "negro_galactico_abismo": "#000000",
    "negro_galactico_vacio": "#040408",
    "negro_galactico_nebulosa_oscura": "#0E0E1A",
    "negro_galactico_profundo": "#1A1A2A",
    "negro_galactico_cosmico": "#2A1A44",
    "negro_galactico_estelar": "#3A2A66",
    "negro_galactico_nacarado": "#4A5078",
    "negro_galactico_brillo": "#7A80AA",
    "negro_galactico_destello": "#C4C8E8",
}
PALETTES["naranjas_galacticos"] = {
    "naranja_galactico": "#E0540A",
    "naranja_galactico_abismo": "#0C0300",
    "naranja_galactico_vacio": "#240A00",
    "naranja_galactico_nebulosa_oscura": "#4A1400",
    "naranja_galactico_profundo": "#8A2A06",
    "naranja_galactico_cosmico": "#FF7A1A",
    "naranja_galactico_estelar": "#FFB020",
    "naranja_galactico_nacarado": "#FF8A55",
    "naranja_galactico_brillo": "#FFD08A",
    "naranja_galactico_destello": "#FFF0DC",
}
PALETTES["verdes_galacticos"] = {
    "verde_galactico": "#0E8A55",
    "verde_galactico_abismo": "#010A06",
    "verde_galactico_vacio": "#04261A",
    "verde_galactico_nebulosa_oscura": "#08402A",
    "verde_galactico_profundo": "#0B6A40",
    "verde_galactico_cosmico": "#12A860",
    "verde_galactico_estelar": "#2AE6A0",
    "verde_galactico_nacarado": "#6AFFC4",
    "verde_galactico_brillo": "#B6FFE0",
    "verde_galactico_destello": "#EAFFF6",
}

LIGHT_DIRECTIONS = {
    "top-left": (-1, -1), "arriba-izquierda": (-1, -1),
    "top": (0, -1), "arriba": (0, -1),
    "top-right": (1, -1), "arriba-derecha": (1, -1),
    "left": (-1, 0), "izquierda": (-1, 0),
    "right": (1, 0), "derecha": (1, 0),
    "bottom-left": (-1, 1), "abajo-izquierda": (-1, 1),
    "bottom": (0, 1), "abajo": (0, 1),
    "bottom-right": (1, 1), "abajo-derecha": (1, 1),
}


def _norm(text):
    """Minúsculas, sin acentos y con guiones bajos: 'Café Claro' -> 'cafe_claro'."""
    text = unicodedata.normalize("NFD", str(text).strip().lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return text.replace(" ", "_")


def _base_rgb(text):
    """Resuelve '#RRGGBB', un nombre CSS o 'paleta:nombre'."""
    if ":" in text:
        pal, nombre = (_norm(t) for t in text.split(":", 1))
        if pal not in PALETTES:
            raise ValueError(f"no existe la paleta '{pal}' (usa list_palettes)")
        if nombre not in PALETTES[pal]:
            raise ValueError(f"la paleta '{pal}' no tiene '{nombre}' (usa get_palette)")
        text = PALETTES[pal][nombre]
    return ImageColor.getrgb(text)


def _shade(rgb, level):
    """Aclara (nivel > 0) u oscurece (nivel < 0) un color.

    Las luces se mueven un poco hacia amarillo y las sombras hacia azul/violeta,
    que es la técnica clásica del pixel art.
    """
    if level == 0:
        return tuple(rgb[:3])
    r, g, b = (c / 255 for c in rgb[:3])
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    l = min(1.0, max(0.0, l + 0.09 * level))
    target = 0.11 if level > 0 else 0.70
    diff = ((target - h + 0.5) % 1) - 0.5
    h = (h + diff * min(0.3, 0.05 * abs(level))) % 1
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return (round(r * 255), round(g * 255), round(b * 255))


def _hex(rgba):
    return "#{:02X}{:02X}{:02X}".format(*rgba[:3])


def _color(value):
    """Convierte un color a RGBA.

    Formatos: '#RRGGBB', nombre CSS ('tomato'), 'paleta:nombre' ('pastel:rosa')
    o 'transparent'. Al final se puede añadir '@N' para luz o sombra:
    '@+2' aclara dos niveles, '@-1' oscurece uno ('pastel:rosa@-2').
    """
    if value is None or str(value).strip().lower() in ("", "none", "transparent"):
        return (0, 0, 0, 0)
    try:
        text, level = str(value).strip(), 0
        if "@" in text:
            text, lvl = text.rsplit("@", 1)
            level = int(lvl)
        rgb = _base_rgb(text.strip())
    except ValueError as e:
        raise ValueError(
            f"Color no válido {value!r}: {e}. Usa #RRGGBB, un nombre CSS o "
            "paleta:nombre (ej. pastel:rosa), con @+1 / @-1 para luz o sombra."
        )
    alpha = rgb[3] if len(rgb) == 4 else 255
    return (*_shade(rgb, level), alpha)


def _get(name):
    if name not in canvases:
        raise ValueError(f"No existe el lienzo '{name}'. Créalo con new_canvas.")
    return canvases[name]


def _put(canvas, x, y, color):
    if 0 <= x < canvas["w"] and 0 <= y < canvas["h"]:
        canvas["px"][y][x] = color


@mcp.tool()
def new_canvas(name: str, width: int, height: int, background: str = "transparent") -> str:
    """Crea un lienzo nuevo (máximo 2000x2000). Si el nombre ya existe, lo reemplaza."""
    if not (1 <= width <= MAX_SIZE and 1 <= height <= MAX_SIZE):
        raise ValueError(f"El tamaño debe estar entre 1 y {MAX_SIZE} píxeles.")
    bg = _color(background)
    canvases[name] = {
        "w": width,
        "h": height,
        "px": [[bg for _ in range(width)] for _ in range(height)],
    }
    return f"Lienzo '{name}' creado: {width}x{height}."


@mcp.tool()
def list_canvases() -> str:
    """Lista los lienzos que existen y su tamaño."""
    if not canvases:
        return "No hay lienzos todavía."
    return "\n".join(f"{n}: {c['w']}x{c['h']}" for n, c in canvases.items())


@mcp.tool()
def set_pixels(name: str, pixels: list[dict]) -> str:
    """Pinta píxeles sueltos. Cada elemento: {"x": 3, "y": 5, "color": "#FF0000"}."""
    canvas = _get(name)
    for p in pixels:
        _put(canvas, int(p["x"]), int(p["y"]), _color(p.get("color")))
    return f"{len(pixels)} píxeles pintados."


@mcp.tool()
def draw_rows(name: str, rows: list[str], palette: dict, x: int = 0, y: int = 0) -> str:
    """Dibuja un sprite con filas de texto. Cada carácter es un color de la paleta.

    Ejemplo: rows=["..RR..", ".RRRR."], palette={"R": "#E63946"}.
    '.' y ' ' son transparentes si no están en la paleta.
    """
    canvas = _get(name)
    for dy, row in enumerate(rows):
        for dx, ch in enumerate(row):
            if ch in palette:
                color = _color(palette[ch])
            elif ch in (".", " "):
                continue
            else:
                raise ValueError(f"El carácter {ch!r} no está en la paleta.")
            _put(canvas, x + dx, y + dy, color)
    return f"{len(rows)} filas dibujadas."


@mcp.tool()
def fill_rect(name: str, x: int, y: int, width: int, height: int, color: str) -> str:
    """Rellena un rectángulo con un color."""
    canvas = _get(name)
    col = _color(color)
    for yy in range(y, y + height):
        for xx in range(x, x + width):
            _put(canvas, xx, yy, col)
    return "Rectángulo rellenado."


@mcp.tool()
def draw_line(name: str, x0: int, y0: int, x1: int, y1: int, color: str) -> str:
    """Dibuja una línea de píxeles entre dos puntos."""
    canvas = _get(name)
    col = _color(color)
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx + dy
    while True:
        _put(canvas, x0, y0, col)
        if x0 == x1 and y0 == y1:
            break
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x0 += sx
        if e2 <= dx:
            err += dx
            y0 += sy
    return "Línea dibujada."


@mcp.tool()
def flood_fill(name: str, x: int, y: int, color: str) -> str:
    """Rellena con un color la zona conectada del mismo color (como el bote de pintura)."""
    canvas = _get(name)
    if not (0 <= x < canvas["w"] and 0 <= y < canvas["h"]):
        raise ValueError("El punto está fuera del lienzo.")
    new = _color(color)
    target = canvas["px"][y][x]
    if target == new:
        return "Nada que rellenar."
    stack = [(x, y)]
    count = 0
    while stack:
        cx, cy = stack.pop()
        if not (0 <= cx < canvas["w"] and 0 <= cy < canvas["h"]):
            continue
        if canvas["px"][cy][cx] != target:
            continue
        canvas["px"][cy][cx] = new
        count += 1
        stack.extend([(cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)])
    return f"{count} píxeles rellenados."


@mcp.tool()
def list_palettes() -> str:
    """Lista las paletas: estilos (pastel, oscuros, claros, vivos, tierra, neon, grises, gameboy),
    familias (rojos, naranjas, amarillos, verdes, azules, morados, rosas, marrones, neutros)
    personajes (piel, piel_detalles, pelo) y colecciones (desierto, calidos, nordicos, noche,
    joyas_metales, verdes_organicos, azules_profundos, minerales, industriales, cielo_agua) y temáticas (flores, frutas, dulces, comida, madera, gemas,
    espacio, ojos, otono, invierno, playa, neon_extra, pastel_extra, oscuros_extra, claros_extra,
    grises_calidos_frios) y variantes de piel (piel_fitzpatrick, piel_monk, piel_calido, piel_frio,
    piel_neutro, piel_oliva, piel_marcas, piel_estados, piel_fantasia). Usa skin_tones para ver todas las pieles.
    Azules por tipo: azules, azules_profundos, azules_claros, azules_medios, azules_oscuros,
    azules_grisaceos, azules_verdosos, azules_violaceos, azules_electricos, azules_naturales,
    azules_rampa (usa family_tones('azules') para verlos todos juntos).
    Morados por tipo: morados, morados_claros, morados_medios, morados_oscuros, morados_rosados,
    morados_azulados, morados_grisaceos, morados_electricos, morados_naturales, morados_rampa
    (family_tones('morados') los muestra todos).
    Rojos por tipo: rojos, rojos_claros, rojos_medios, rojos_oscuros, rojos_anaranjados, rojos_rosados,
    rojos_vinos, rojos_grisaceos, rojos_electricos, rojos_naturales, rojos_rampa
    (family_tones('rojos') los muestra todos).
    Amarillos por tipo: amarillos, amarillos_claros, amarillos_medios, amarillos_oscuros,
    amarillos_dorados, amarillos_verdosos, amarillos_grisaceos, amarillos_electricos,
    amarillos_naturales, amarillos_rampa (family_tones('amarillos') los muestra todos).
    Verdes: verdes_claros, verdes_medios, verdes_oscuros, verdes_amarillentos, verdes_azulados,
    verdes_grisaceos, verdes_electricos, verdes_naturales, verdes_rampa.
    Naranjas: naranjas_claros, naranjas_medios, naranjas_oscuros, naranjas_rojizos,
    naranjas_amarillentos, naranjas_grisaceos, naranjas_electricos, naranjas_naturales, naranjas_rampa.
    Negros: negros_tintados, negros_materiales, negros_rampa.
    Grises: grises_claros, grises_medios, grises_oscuros, grises_beige, grises_azulados, grises_verdosos,
    grises_rosados, grises_naturales, grises_rampa.
    Blancos: blancos_tintados, blancos_materiales, blancos_rampa.
    (family_tones('verdes'), ('naranjas'), ('negros'), ('grises') o ('blancos') los muestran todos).
    Extras: azules_claros_extra (31 azules claros más) y verdes_oscuros_extra (35 verdes oscuros más)."""
    return "\n".join(f"{n}: {len(c)} colores" for n, c in PALETTES.items())


@mcp.tool()
def family_tones(prefix: str) -> str:
    """Muestra juntas todas las paletas cuyo nombre empieza con un prefijo (ej. 'azules', 'piel', 'verdes')."""
    key = _norm(prefix)
    found = [(k, v) for k, v in PALETTES.items() if k.startswith(key)]
    if not found:
        raise ValueError(f"No hay paletas que empiecen con '{prefix}'. Usa list_palettes.")
    return "\n".join(f"{k} ({len(v)}): " + ", ".join(v) for k, v in found)


@mcp.tool()
def skin_tones() -> str:
    """Muestra todas las paletas de piel juntas (escalas, subtonos, marcas, estados y fantasía)."""
    out = []
    for key, colors in PALETTES.items():
        if key.startswith("piel"):
            out.append(f"{key} ({len(colors)}): " + ", ".join(colors))
    return "\n".join(out)


@mcp.tool()
def get_palette(name: str) -> str:
    """Muestra los colores de una paleta. Se usan como 'paleta:color', ej. 'pastel:rosa'."""
    key = _norm(name)
    if key not in PALETTES:
        raise ValueError(f"No existe la paleta '{name}'. Usa list_palettes.")
    return "\n".join(f"{key}:{n} = {h}" for n, h in PALETTES[key].items())


@mcp.tool()
def shade_ramp(color: str, steps: int = 5) -> str:
    """Genera una rampa de luz y sombra de un color, de más oscuro a más claro.

    Sirve para dar volumen: usa el tono oscuro para sombra y el claro para luz.
    """
    steps = max(2, min(int(steps), 9))
    base = _color(color)
    lines = []
    for i in range(steps):
        level = i - steps // 2
        lines.append(f"nivel {level:+d}: {_hex(_shade(base, level))}")
    return "\n".join(lines)


@mcp.tool()
def adjust_canvas(name: str, level: int) -> str:
    """Aclara (positivo) u oscurece (negativo) todo el dibujo, de -4 a 4. Útil para día o noche."""
    canvas = _get(name)
    level = max(-4, min(int(level), 4))
    for y in range(canvas["h"]):
        for x in range(canvas["w"]):
            col = canvas["px"][y][x]
            if col[3] > 0:
                canvas["px"][y][x] = (*_shade(col, level), col[3])
    return f"Dibujo ajustado {level:+d} niveles."


@mcp.tool()
def enhance_canvas(name: str, upscale: int = 1, clean_noise: bool = True, max_colors: int = 0,
                   contrast: int = 0, saturation: int = 0, output: str = "") -> str:
    """Mejora la calidad de un pixel art.

    upscale: 1 (no cambia el tamaño), 2, 4 u 8. Agranda con el algoritmo Scale2x (EPX), que suaviza
    escalones y diagonales sin mezclar colores, así que el estilo pixel se conserva.
    clean_noise: quita píxeles sueltos que quedaron como ruido (un píxel rodeado por otro color).
    max_colors: si es mayor que 0, reduce el dibujo a ese número de colores para unificar la paleta.
    contrast y saturation: de -3 a 3, para dar más fuerza o más suavidad a los colores.
    output: nombre del lienzo nuevo. Si lo dejas vacío, mejora el mismo lienzo.
    """
    src = _get(name)
    upscale = int(upscale)
    if upscale not in (1, 2, 4, 8):
        raise ValueError("upscale debe ser 1, 2, 4 u 8.")
    if src["w"] * upscale > MAX_SIZE or src["h"] * upscale > MAX_SIZE:
        raise ValueError(f"El resultado pasaría de {MAX_SIZE}x{MAX_SIZE}. Usa un upscale menor.")
    w, h = src["w"], src["h"]
    px = [row[:] for row in src["px"]]
    notes = []

    if clean_noise:
        fixed = 0
        for y in range(h):
            for x in range(w):
                c = src["px"][y][x]
                nb = [src["px"][yy][xx] for xx, yy in ((x, y - 1), (x, y + 1), (x - 1, y), (x + 1, y))
                      if 0 <= xx < w and 0 <= yy < h]
                if len(nb) >= 3 and all(n == nb[0] for n in nb) and nb[0] != c:
                    px[y][x] = nb[0]
                    fixed += 1
        notes.append(f"{fixed} píxeles sueltos limpiados")

    contrast = max(-3, min(int(contrast), 3))
    saturation = max(-3, min(int(saturation), 3))
    if contrast or saturation:
        for y in range(h):
            for x in range(w):
                c = px[y][x]
                if c[3] == 0:
                    continue
                r, g, b = (v / 255 for v in c[:3])
                hh, ll, ss = colorsys.rgb_to_hls(r, g, b)
                ll = max(0.0, min(1.0, 0.5 + (ll - 0.5) * (1 + 0.15 * contrast)))
                ss = max(0.0, min(1.0, ss * (1 + 0.2 * saturation)))
                r, g, b = colorsys.hls_to_rgb(hh, ll, ss)
                px[y][x] = (round(r * 255), round(g * 255), round(b * 255), c[3])
        notes.append(f"contraste {contrast:+d}, saturación {saturation:+d}")

    if max_colors and int(max_colors) > 0:
        n = max(2, min(int(max_colors), 256))
        img = PILImage.new("RGBA", (w, h))
        img.putdata([c for row in px for c in row])
        alpha = img.getchannel("A")
        q = img.convert("RGB").quantize(colors=n, method=PILImage.FASTOCTREE, dither=PILImage.NONE).convert("RGB")
        a = list(alpha.getdata())
        qd = list(q.getdata())
        px = [[(*qd[y * w + x], a[y * w + x]) for x in range(w)] for y in range(h)]
        notes.append(f"reducido a {n} colores")

    steps = {1: 0, 2: 1, 4: 2, 8: 3}[upscale]
    for _ in range(steps):  # Scale2x / EPX
        H, Wd = len(px), len(px[0])
        out = [[None] * (Wd * 2) for _ in range(H * 2)]
        for y in range(H):
            for x in range(Wd):
                P = px[y][x]
                A = px[y - 1][x] if y > 0 else P
                B = px[y][x + 1] if x < Wd - 1 else P
                C = px[y][x - 1] if x > 0 else P
                D = px[y + 1][x] if y < H - 1 else P
                e0 = A if (C == A and C != D and A != B) else P
                e1 = B if (A == B and A != C and B != D) else P
                e2 = C if (D == C and D != B and C != A) else P
                e3 = D if (B == D and B != A and D != C) else P
                out[2 * y][2 * x], out[2 * y][2 * x + 1] = e0, e1
                out[2 * y + 1][2 * x], out[2 * y + 1][2 * x + 1] = e2, e3
        px = out
    if steps:
        notes.append(f"agrandado x{upscale} con suavizado de escalones")

    dest = output or name
    canvases[dest] = {"w": len(px[0]), "h": len(px), "px": px}
    return f"Lienzo '{dest}' mejorado ({len(px[0])}x{len(px)}): " + ", ".join(notes or ["sin cambios"]) + "."


def _quantize_rgba(px, w, h, n, dither):
    """Reduce a n colores conservando la transparencia."""
    img = PILImage.new("RGBA", (w, h))
    img.putdata([c for row in px for c in row])
    alpha = [c[3] for row in px for c in row]
    q = img.convert("RGB").quantize(
        colors=max(2, min(int(n), 256)), method=PILImage.FASTOCTREE,
        dither=PILImage.FLOYDSTEINBERG if dither else PILImage.NONE).convert("RGB")
    qd = list(q.getdata())
    return [[(*qd[y * w + x], 255 if alpha[y * w + x] >= 128 else 0) for x in range(w)] for y in range(h)]


def _fetch_https(url: str) -> bytes:
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or not u.hostname:
        raise ValueError("La dirección debe empezar con https://")
    for info in socket.getaddrinfo(u.hostname, u.port or 443):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("No se permiten direcciones internas.")
    req = urllib.request.Request(url, headers={"User-Agent": "pixel-art-mcp"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(15_000_001)
    if len(data) > 15_000_000:
        raise ValueError("La imagen pesa más de 15 MB.")
    return data


@mcp.tool()
def import_image(name: str, url: str = "", image_base64: str = "", width: int = 64, height: int = 0,
                 max_colors: int = 16, dither: bool = False, remove_background: bool = False) -> str:
    """Convierte una imagen (foto o dibujo) en pixel art y la guarda como lienzo.

    Da la imagen con url (https) o con image_base64. width es el ancho final en píxeles (la altura
    se calcula para no deformar, o se fija con height). max_colors reduce la paleta (2 a 256).
    dither: tramado para simular más tonos. remove_background: vuelve transparente el color
    dominante de las esquinas.
    """
    if not url and not image_base64:
        raise ValueError("Da una imagen con url o image_base64.")
    raw = _fetch_https(url) if url else base64.b64decode(image_base64.split(",")[-1])
    src = PILImage.open(io.BytesIO(raw)).convert("RGBA")
    width = max(1, min(int(width), MAX_SIZE))
    height = int(height) if height else max(1, round(src.height * width / src.width))
    height = max(1, min(height, MAX_SIZE))
    bg = PILImage.new("RGBA", src.size, (255, 255, 255, 0))
    small = PILImage.alpha_composite(bg, src).resize((width, height), PILImage.BOX)
    px = [[small.getpixel((x, y)) for x in range(width)] for y in range(height)]
    if remove_background:
        corners = [px[0][0], px[0][-1], px[-1][0], px[-1][-1]]
        key = max(set(c[:3] for c in corners), key=lambda c: sum(1 for k in corners if k[:3] == c))
        px = [[(0, 0, 0, 0) if sum(abs(a - b) for a, b in zip(c[:3], key)) < 60 else c for c in row] for row in px]
    px = _quantize_rgba(px, width, height, max_colors, dither)
    canvases[name] = {"w": width, "h": height, "px": px}
    return f"Imagen importada como '{name}': {width}x{height}, {max_colors} colores."


@mcp.tool()
def reduce_palette(name: str, max_colors: int = 16, palette: str = "", dither: bool = False,
                   output: str = "") -> str:
    """Reduce la paleta de un dibujo para que se vea más cohesivo.

    max_colors: número de colores finales (2 a 256), elegidos del propio dibujo.
    palette: si das el nombre de una paleta (ej. 'pastel', 'azules_oscuros', 'gameboy'), cada
    color se cambia por el más parecido de esa paleta y max_colors se ignora.
    output: lienzo nuevo; si lo dejas vacío, cambia el mismo.
    """
    c = _get(name)
    w, h = c["w"], c["h"]
    if palette:
        key = _norm(palette)
        match = next((n for n in PALETTES if _norm(n) == key), None)
        if match is None:
            raise ValueError(f"No existe la paleta '{palette}'. Mira list_palettes.")
        pal = [tuple(int(v[i:i + 2], 16) for i in (1, 3, 5)) for v in PALETTES[match].values()]
        cache = {}
        def near(rgb):
            if rgb not in cache:
                cache[rgb] = min(pal, key=lambda p: (p[0] - rgb[0]) ** 2 * 0.3 + (p[1] - rgb[1]) ** 2 * 0.59 + (p[2] - rgb[2]) ** 2 * 0.11)
            return cache[rgb]
        px = [[(*near(col[:3]), col[3]) if col[3] else col for col in row] for row in c["px"]]
        msg = f"ajustado a la paleta '{match}'"
    else:
        px = _quantize_rgba(c["px"], w, h, max_colors, dither)
        msg = f"reducido a {max_colors} colores"
    dest = output or name
    canvases[dest] = {"w": w, "h": h, "px": px}
    return f"Lienzo '{dest}' {msg}."


@mcp.tool()
def export_png(name: str, scale: int = 1, transparent: bool = True, filename: str = "") -> Image:
    """Exporta el lienzo como PNG, con fondo transparente si transparent es True.

    scale: ampliación entera (1 a 64, se limita para no pasar de 4000 px por lado).
    También guarda una copia en la carpeta 'exports' del servidor.
    """
    c = _get(name)
    scale = max(1, min(int(scale), 64, 4000 // max(c["w"], c["h"])))
    data = bytearray()
    for row in c["px"]:
        for col in row:
            data += bytes(col if (transparent or col[3]) else (255, 255, 255, 255))
    img = PILImage.frombytes("RGBA", (c["w"], c["h"]), bytes(data))
    if not transparent:
        base = PILImage.new("RGBA", img.size, (255, 255, 255, 255))
        img = PILImage.alpha_composite(base, img)
    if scale > 1:
        img = img.resize((c["w"] * scale, c["h"] * scale), PILImage.NEAREST)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    try:
        os.makedirs("exports", exist_ok=True)
        safe = "".join(ch for ch in (filename or name) if ch.isalnum() or ch in "-_") or "pixel"
        with open(os.path.join("exports", safe + ".png"), "wb") as f:
            f.write(buf.getvalue())
    except OSError:
        pass
    return Image(data=buf.getvalue(), format="png")


def _safe_filename(text: str) -> str:
    safe = "".join(ch for ch in str(text) if ch.isalnum() or ch in "-_ ").strip().replace(" ", "_")
    if not safe:
        raise ValueError("El nombre de archivo solo puede tener letras, números, guion y guion bajo.")
    return safe[:80]


@mcp.tool()
def undo(name: str, steps: int = 1) -> str:
    """Deshace los últimos cambios de un lienzo (hasta 20 pasos; 3 en lienzos de más de 1 millón de píxeles)."""
    h = histories.get(name)
    if not h or not h["undo"]:
        return f"No hay nada que deshacer en '{name}'."
    done = 0
    for _ in range(max(1, int(steps))):
        if not h["undo"]:
            break
        h["redo"].append(_snapshot_of(canvases.get(name)))
        snap = h["undo"].pop()
        if snap is None:
            canvases.pop(name, None)
        else:
            canvases[name] = snap
        done += 1
    return f"Deshice {done} paso(s) en '{name}'. Quedan {len(h['undo'])} para deshacer y {len(h['redo'])} para rehacer."


@mcp.tool()
def redo(name: str, steps: int = 1) -> str:
    """Rehace cambios que acabas de deshacer con undo."""
    h = histories.get(name)
    if not h or not h["redo"]:
        return f"No hay nada que rehacer en '{name}'."
    done = 0
    for _ in range(max(1, int(steps))):
        if not h["redo"]:
            break
        h["undo"].append(_snapshot_of(canvases.get(name)))
        snap = h["redo"].pop()
        if snap is None:
            canvases.pop(name, None)
        else:
            canvases[name] = snap
        done += 1
    return f"Rehice {done} paso(s) en '{name}'. Quedan {len(h['undo'])} para deshacer y {len(h['redo'])} para rehacer."


@mcp.tool()
def save_canvas(name: str, filename: str = "") -> str:
    """Guarda el lienzo en un archivo PNG (sin perder colores ni transparencia) en la carpeta de guardados del servidor.

    filename: nombre del archivo sin extensión; si lo dejas vacío usa el nombre del lienzo.
    Si el servidor está en un hosting gratuito, esos archivos pueden borrarse al reiniciarlo.
    """
    c = _get(name)
    fname = _safe_filename(filename or name)
    data = bytearray()
    for row in c["px"]:
        for col in row:
            data += bytes(col)
    img = PILImage.frombytes("RGBA", (c["w"], c["h"]), bytes(data))
    os.makedirs(SAVE_DIR, exist_ok=True)
    path = os.path.join(SAVE_DIR, fname + ".png")
    img.save(path, format="PNG")
    return f"Lienzo '{name}' guardado como '{fname}' ({c['w']}x{c['h']})."


@mcp.tool()
def load_canvas(filename: str, name: str = "") -> str:
    """Abre un lienzo guardado antes con save_canvas. name es el nombre del lienzo cargado (por defecto, el del archivo)."""
    fname = _safe_filename(filename)
    path = os.path.join(SAVE_DIR, fname + ".png")
    if not os.path.isfile(path):
        raise ValueError(f"No existe el guardado '{fname}'. Mira list_saves.")
    img = PILImage.open(path).convert("RGBA")
    if img.width > MAX_SIZE or img.height > MAX_SIZE:
        raise ValueError(f"El archivo pasa de {MAX_SIZE}x{MAX_SIZE}.")
    data = img.tobytes()
    w, h = img.size
    px = [[tuple(data[(y * w + x) * 4:(y * w + x) * 4 + 4]) for x in range(w)] for y in range(h)]
    dest = name or fname
    canvases[dest] = {"w": w, "h": h, "px": px}
    return f"Guardado '{fname}' abierto como lienzo '{dest}' ({w}x{h})."


@mcp.tool()
def list_saves() -> str:
    """Lista los lienzos guardados en el servidor."""
    if not os.path.isdir(SAVE_DIR):
        return "No hay guardados todavía."
    items = []
    for f in sorted(os.listdir(SAVE_DIR)):
        if f.endswith(".png"):
            try:
                with PILImage.open(os.path.join(SAVE_DIR, f)) as im:
                    items.append(f"{f[:-4]}: {im.width}x{im.height}")
            except Exception:
                continue
    return "\n".join(items) or "No hay guardados todavía."


@mcp.tool()
def delete_save(filename: str) -> str:
    """Borra un guardado del servidor."""
    path = os.path.join(SAVE_DIR, _safe_filename(filename) + ".png")
    if not os.path.isfile(path):
        raise ValueError("Ese guardado no existe.")
    os.remove(path)
    return f"Guardado '{filename}' borrado."


def _lerp_rgb(a, b, k):
    return tuple(round(a[i] + (b[i] - a[i]) * k) for i in range(3))


def _lum(rgb):
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255


@mcp.tool()
def hue_ramp(color: str, steps: int = 5, shadow_tint: str = "", light_tint: str = "", strength: int = 2) -> str:
    """Rampa de un color con cambio de tono: las sombras se van hacia un color frío y las luces hacia uno cálido.

    steps: de 3 a 11 colores, de la sombra más oscura a la luz más clara.
    shadow_tint y light_tint: colores hacia los que se inclinan sombras y luces (por defecto violeta y amarillo cálido).
    strength: de 1 a 5, qué tanto se acercan a esos colores.
    Devuelve los códigos hexadecimales, listos para usar en cualquier herramienta.
    """
    base = _color(color)[:3]
    steps = max(3, min(int(steps), 11))
    strength = max(1, min(int(strength), 5))
    st = _color(shadow_tint or "#5A3FA0")[:3]
    lt = _color(light_tint or "#FFE9A8")[:3]
    mid = (steps - 1) / 2
    out = []
    for i in range(steps):
        level = (i - mid) * (2.5 / max(1, mid))
        c = _shade(base, level)
        k = abs(i - mid) / mid * 0.09 * strength
        c = _lerp_rgb(c, st if i < mid else lt, k) if i != mid else c
        out.append(f"{i + 1}: {_hex(c)}")
    return "\n".join(out)


@mcp.tool()
def tint_canvas(name: str, shadow_color: str = "#4B3F9E", light_color: str = "#FFE2A0", strength: int = 2) -> str:
    """Da un tono a todo el dibujo: las zonas oscuras se tiñen con shadow_color y las claras con light_color.

    Sirve para que las sombras no sean solo gris oscuro. strength va de 1 a 5.
    """
    c = _get(name)
    k = 0.08 * max(1, min(int(strength), 5))
    sc, lc = _color(shadow_color)[:3], _color(light_color)[:3]
    for y in range(c["h"]):
        row = c["px"][y]
        for x in range(c["w"]):
            col = row[x]
            if col[3] == 0:
                continue
            l = _lum(col)
            if l < 0.5:
                rgb = _lerp_rgb(col[:3], sc, k * (1 - 2 * l))
            else:
                rgb = _lerp_rgb(col[:3], lc, k * (2 * l - 1))
            row[x] = (*rgb, col[3])
    return "Tono aplicado al dibujo."


# ---------------------------------------------------------------- iluminación
_DIR_ANGLES = {"right": 0, "derecha": 0, "down": 90, "abajo": 90, "left": 180, "izquierda": 180,
               "up": 270, "arriba": 270, "down-right": 45, "abajo-derecha": 45, "down-left": 135,
               "abajo-izquierda": 135, "up-left": 225, "arriba-izquierda": 225, "up-right": 315, "arriba-derecha": 315}
_BAYER4 = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


def _np_canvas(c):
    import numpy as np
    return np.array(c["px"], dtype=np.float32).reshape(c["h"], c["w"], 4)


def _store_np(c, arr):
    import numpy as np
    a = np.clip(np.rint(arr), 0, 255).astype(np.uint8)
    c["px"] = [[tuple(int(v) for v in p) for p in row] for row in a.tolist()]


def _one_light(arr, L):
    """Suma (modo pantalla) una luz a arr (H,W,4 float). L: dict con x, y, radius, color, intensity..."""
    import numpy as np
    h, w = arr.shape[:2]
    x0, y0 = float(L["x"]), float(L["y"])
    R = max(1.0, float(L.get("radius", 40)))
    inten = float(L.get("intensity", 0.8))
    fall = max(0.2, float(L.get("falloff", 2.0)))
    col = np.array(_color(L.get("color", "#FFD27A"))[:3], dtype=np.float32) / 255
    xa, xb = max(0, int(x0 - R)), min(w, int(x0 + R) + 2)
    ya, yb = max(0, int(y0 - R)), min(h, int(y0 + R) + 2)
    if xa >= xb or ya >= yb:
        return
    yy, xx = np.mgrid[ya:yb, xa:xb].astype(np.float32)
    dx, dy = xx + 0.5 - x0, yy + 0.5 - y0
    d = np.sqrt(dx * dx + dy * dy) / R
    k = np.clip(1 - d, 0, 1) ** fall
    k[d < 0.08] = 1.0
    if str(L.get("shape", "point")).lower() in ("cone", "cono", "haz"):
        a = L.get("direction", "down")
        ang = _DIR_ANGLES.get(str(a).lower()) if not str(a).lstrip("-").replace(".", "").isdigit() else float(a)
        if ang is None:
            raise ValueError(f"direction no válida {a!r}: usa un ángulo en grados o arriba/abajo/izquierda/derecha.")
        spread = max(1.0, float(L.get("spread", 35)))
        diff = np.abs((np.degrees(np.arctan2(dy, dx)) - ang + 180) % 360 - 180)
        k = k * np.clip(1 - diff / spread, 0, 1) ** 0.8
        k[d < 0.04] = np.maximum(k[d < 0.04], 1.0)
    steps = int(L.get("steps", 0))
    if steps > 0:
        k = np.floor(k * steps + 0.5) / steps
    if L.get("dither"):
        bay = (np.array(_BAYER4, dtype=np.float32) + 0.5) / 16
        b = bay[(yy.astype(int) % 4), (xx.astype(int) % 4)]
        q = max(2, steps or 4)
        k = np.floor(k * q + b) / q
    k = k * inten
    reg = arr[ya:yb, xa:xb]
    alpha = reg[..., 3:4] > 0
    for i in range(3):
        base = reg[..., i] / 255
        reg[..., i] = np.where(alpha[..., 0], (1 - (1 - base) * (1 - np.clip(k * col[i], 0, 1))) * 255, reg[..., i])


@mcp.tool()
def add_light(name: str, x: int, y: int, radius: int = 40, color: str = "#FFD27A", intensity: float = 0.8,
              falloff: float = 2.0, shape: str = "point", direction: str = "down", spread: float = 35,
              steps: int = 0, dither: bool = False) -> str:
    """Añade una fuente de luz (farol, ventana, vela, sol, linterna...) que ilumina lo que tiene alrededor.

    x, y: dónde está la luz. radius: hasta dónde llega. color: color de la luz. intensity: 0 a 1.5.
    falloff: cómo se apaga (1 suave, 2 normal, 4 concentrada).
    shape: 'point' (círculo de luz) o 'cone' (haz dirigido, como un faro o una linterna);
    direction: ángulo en grados (0 = derecha, 90 = abajo) o arriba/abajo/izquierda/derecha; spread: apertura del haz en grados.
    steps: reparte la luz en N bandas, para el aspecto de pixel art. dither: tramado en vez de degradado liso.
    Solo ilumina píxeles pintados (no toca lo transparente).
    """
    c = _get(name)
    _need_cv()
    arr = _np_canvas(c)
    _one_light(arr, dict(x=x, y=y, radius=radius, color=color, intensity=intensity, falloff=falloff,
                         shape=shape, direction=direction, spread=spread, steps=steps, dither=dither))
    _store_np(c, arr)
    return f"Luz añadida en ({x},{y}) con radio {radius}."


@mcp.tool()
def add_lights(name: str, lights: list[dict]) -> str:
    """Añade varias luces de una vez. Cada luz es un diccionario con las mismas opciones que add_light:
    {"x":..,"y":..,"radius":..,"color":"#FFD27A","intensity":0.8,"shape":"point"|"cone","direction":"left","spread":30,"steps":4,"dither":false}.
    """
    c = _get(name)
    _need_cv()
    arr = _np_canvas(c)
    for L in lights:
        if "x" not in L or "y" not in L:
            raise ValueError("Cada luz necesita x e y.")
        _one_light(arr, L)
    _store_np(c, arr)
    return f"{len(lights)} luces añadidas."


def _ambient(c, color, amount, keep_bright):
    import numpy as np
    arr = _np_canvas(c)
    amb = np.array(_color(color)[:3], dtype=np.float32) / 255
    rgb = arr[..., :3] / 255
    lum = (rgb * np.array([0.299, 0.587, 0.114], dtype=np.float32)).sum(-1, keepdims=True)
    mult = 1 - float(amount) + float(amount) * amb * 2.0
    mult = np.clip(mult, 0, 1.2)
    protect = np.clip((lum - float(keep_bright)) / max(1e-3, 1 - float(keep_bright)), 0, 1)
    out = rgb * (mult * (1 - protect) + protect)
    arr[..., :3] = np.where(arr[..., 3:4] > 0, out * 255, arr[..., :3])
    _store_np(c, arr)


@mcp.tool()
def ambient_light(name: str, color: str = "#1B1F4A", amount: float = 0.5, keep_bright: float = 0.85) -> str:
    """Cambia la luz ambiente de toda la escena (noche, atardecer, cueva) para que luego las luces destaquen.

    color: tono del ambiente (azul oscuro = noche). amount: 0 a 1. keep_bright: lo más brillante que este
    valor (0-1) de luminosidad no se oscurece, así las lámparas, ventanas y el sol conservan su brillo.
    """
    c = _get(name)
    _need_cv()
    _ambient(c, color, amount, keep_bright)
    return "Luz ambiente aplicada."


@mcp.tool()
def auto_light(name: str, threshold: float = 0.88, radius: float = 0, intensity: float = 0.55,
               ambient: float = 0.0, ambient_color: str = "#1B1F4A", steps: int = 0, dither: bool = False,
               max_lights: int = 40, min_area: int = 14, max_area_frac: float = 0.05, contrast: float = 0.12) -> str:
    """Busca solo las zonas que deben emitir luz (ventanas encendidas, faroles, linternas, el sol, fuego) y les pone su resplandor.

    Detecta grupos de píxeles muy brillantes (luminosidad > threshold), toma su color y crea una luz alrededor.
    radius: 0 = automático según el tamaño de cada zona. ambient: si > 0, oscurece antes la escena (0.3 a 0.6 para noche)
    protegiendo las zonas que emiten luz. max_area_frac: ignora zonas enormes (ej. el cielo) mayores a esa fracción del lienzo.
    contrast: cuánto debe destacar una zona sobre su entorno para contar como luz (0.08 detecta más, 0.2 menos).
    steps/dither: aspecto de pixel art (bandas o tramado).
    """
    c = _get(name)
    _need_cv()
    import cv2
    import numpy as np
    arr = _np_canvas(c)
    h, w = c["h"], c["w"]
    rgb = arr[..., :3] / 255
    lum = (rgb * np.array([0.299, 0.587, 0.114], dtype=np.float32)).sum(-1)
    mx, mn = rgb.max(-1), rgb.min(-1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-3), 0)
    mask = ((lum > float(threshold)) & (arr[..., 3] > 0)).astype(np.uint8)
    # los blancos casi neutros (nubes, espuma) no son luces; sí lo son los cálidos o muy brillantes
    mask &= ((sat > 0.12) | (lum > 0.97)).astype(np.uint8)
    # una luz destaca de lo que la rodea: se exige contraste local (no cuentan franjas blancas ni reflejos sueltos)
    sig = max(3.0, 0.03 * max(w, h))
    local = lum - cv2.GaussianBlur(lum.astype(np.float32), (0, 0), sig)
    mask &= (local > float(contrast)).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(mask, connectivity=8)
    comps = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < min_area or area > max_area_frac * w * h:
            continue
        comps.append((area, i))
    comps.sort(reverse=True)
    comps = comps[:max_lights]
    lights = []
    for area, i in comps:
        m = lab == i
        col = (rgb[m].mean(0) * 255)
        r = float(radius) if radius > 0 else max(8.0, min(0.12 * max(w, h), 2.2 * (area ** 0.5) + 6))
        lights.append(dict(x=float(cent[i][0]), y=float(cent[i][1]), radius=r,
                           color="#{:02X}{:02X}{:02X}".format(*[int(min(255, v)) for v in col]),
                           intensity=intensity, falloff=2.2, steps=steps, dither=dither))
    if ambient > 0:
        _ambient(c, ambient_color, ambient, min(0.97, threshold))
        arr = _np_canvas(c)
    for L in lights:
        _one_light(arr, L)
    _store_np(c, arr)
    return f"Se detectaron {len(lights)} fuentes de luz y se les añadió resplandor."



@mcp.tool()
def cast_shadow(name: str, light: str = "top-left", length: float = 1.0, mode: str = "ground",
                color: str = "", background: str = "", dither: bool = False) -> str:
    """Proyecta la sombra del dibujo sobre el suelo, según la dirección de la luz.

    light: de dónde viene la luz (top-left, top, top-right, left, right, o en español).
    mode: 'ground' = sombra tendida en el suelo desde la base del objeto; 'drop' = silueta desplazada, como sombra paralela.
    length: largo de la sombra (0.3 corta, 1 normal, 2 larga).
    color: color fijo de la sombra. Si lo dejas vacío se oscurece el fondo (o se usa negro translúcido en lo transparente).
    background: color del fondo si no es transparente; ese color cuenta como vacío y es donde cae la sombra.
    dither: sombra con tramado, más suave.
    """
    c = _get(name)
    key = _norm(light)
    if key not in LIGHT_DIRECTIONS:
        raise ValueError("Dirección de luz no válida. Usa top-left, top, top-right, left, right, etc.")
    lx, ly = LIGHT_DIRECTIONS[key]
    if ly > 0:
        raise ValueError("La luz debe venir de arriba o de un lado.")
    w, h = c["w"], c["h"]
    bg = _color(background)[:3] if background else None
    px = c["px"]

    def empty(col):
        return col[3] == 0 or (bg is not None and col[:3] == bg)

    mask = [[not empty(px[y][x]) for x in range(w)] for y in range(h)]
    ys = [y for y in range(h) if any(mask[y])]
    if not ys:
        return "No hay dibujo al que ponerle sombra."
    yb = max(ys)
    length = max(0.1, min(float(length), 4.0))
    target = set()
    if mode == "drop":
        n = max(1, round(3 * length))
        dx, dy = -lx, -ly
        for y in range(h):
            for x in range(w):
                if mask[y][x]:
                    for s_ in range(1, n + 1):
                        tx, ty = x + dx * s_, y + dy * s_ + (0 if dy else s_ // 2)
                        if 0 <= tx < w and 0 <= ty < h and not mask[ty][tx]:
                            target.add((tx, ty))
    else:
        flat = 0.35 * length
        height = yb - ys[0] + 1
        maxdrop = int(height * flat) + 2
        for Y in range(yb, min(h, yb + maxdrop + 1)):
            hh = (Y - yb) / flat if flat else 0
            for X in range(-int(height * length) - 2, w + int(height * length) + 2):
                sx = int(round(X + lx * hh * length))  # la sombra va al lado contrario de la luz
                sy = int(round(yb - hh))
                if 0 <= sx < w and 0 <= sy < h and mask[sy][sx] and 0 <= X < w and 0 <= Y < h and not mask[Y][X]:
                    target.add((X, Y))
    fixed = _color(color) if color else None
    n = 0
    for (x, y) in target:
        if dither and (x + y) % 2:
            continue
        cur = px[y][x]
        if fixed is not None:
            px[y][x] = fixed
        elif cur[3] == 0:
            px[y][x] = (0, 0, 0, 110)
        else:
            px[y][x] = (*_shade(cur, -2), cur[3])
        n += 1
    return f"Sombra proyectada ({n} píxeles)."


TEXTURES = {
    "pasto": ("#4F9A3C", "#2F6B2A", "#86C94B"), "ladrillo": ("#B5533A", "#6E3A2E", "#D07A55"),
    "madera": ("#9C6B3E", "#5E3B20", "#C08A57"), "agua": ("#3E86C6", "#2A5F9E", "#8FD0F0"),
    "piedra": ("#8A8F98", "#4E535C", "#B6BBC4"), "arena": ("#E6CB8A", "#C9A55F", "#F6E6B4"),
    "nieve": ("#EEF4FA", "#B9CDE3", "#FFFFFF"), "tierra": ("#7A5236", "#4A2F1E", "#A47550"),
    "nubes": ("#EAF3FB", "#A9C0DA", "#FFFFFF"), "tejas": ("#B04A3A", "#6B2A24", "#D96C52"),
    "adoquin": ("#9A9388", "#5A554D", "#BDB6A8"),
}


def _hash01(x, y, seed):
    h = (x * 374761393 + y * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFF) / 65535.0


def _vnoise(x, y, seed):
    ix, iy = int(x // 1), int(y // 1)
    fx, fy = x - ix, y - iy
    u, v = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    a, b = _hash01(ix, iy, seed), _hash01(ix + 1, iy, seed)
    c_, d = _hash01(ix, iy + 1, seed), _hash01(ix + 1, iy + 1, seed)
    return (a * (1 - u) + b * u) * (1 - v) + (c_ * (1 - u) + d * u) * v


def _tex_index(kind, x, y, seed):
    """Devuelve 0 = base, 1 = sombra, 2 = luz para el píxel (x, y) de la textura."""
    if kind == "pasto":
        n = _hash01(x, y, seed)
        if _hash01(x, y // 2, seed + 3) > 0.9: return 2
        if n < 0.2: return 1
        return 2 if n > 0.9 else 0
    if kind == "ladrillo":
        row = y // 4
        if y % 4 == 3: return 1
        off = 4 if row % 2 else 0
        if (x + off) % 8 == 7: return 1
        n = _hash01((x + off) // 8, row, seed)
        return 2 if (n > 0.8 and y % 4 == 0) else (1 if n < 0.12 and y % 4 == 2 else 0)
    if kind == "madera":
        if y % 6 == 5: return 1
        plank = y // 6
        seam = (plank * 13 + seed * 7) % 24
        if x % 24 == seam and y % 6 != 0: return 1
        g = _vnoise(x * 0.18, y * 1.7, seed)
        return 2 if g > 0.72 else (1 if g < 0.2 else 0)
    if kind == "agua":
        wv = (x * 0.55 + _vnoise(x * 0.1, y * 0.5, seed) * 6) % 9
        if y % 4 == 1 and wv < 3: return 2
        return 1 if (y % 4 == 3 and _hash01(x // 3, y, seed) > 0.6) else 0
    if kind == "piedra":
        cx0, cy0 = x // 7, y // 6
        best, second = 9, 9
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                px_ = (cx0 + i) * 7 + _hash01(cx0 + i, cy0 + j, seed) * 6
                py_ = (cy0 + j) * 6 + _hash01(cx0 + i, cy0 + j, seed + 9) * 5
                dd = ((x - px_) ** 2 + (y - py_) ** 2) ** 0.5
                if dd < best: best, second = dd, best
                elif dd < second: second = dd
        if second - best < 0.9: return 1
        return 2 if (_hash01(x // 3, y // 3, seed) > 0.7) else 0
    if kind == "arena":
        n = _hash01(x, y, seed)
        if (x + y * 2) % 11 == 0 and n > 0.4: return 1
        return 1 if n < 0.06 else (2 if n > 0.95 else 0)
    if kind == "nieve":
        n = _vnoise(x * 0.25, y * 0.25, seed)
        if n < 0.3: return 1
        return 2 if _hash01(x, y, seed) > 0.96 else 0
    if kind == "tierra":
        n = _vnoise(x * 0.35, y * 0.35, seed)
        if _hash01(x, y, seed + 5) > 0.97: return 2
        return 1 if n < 0.35 else (2 if n > 0.8 else 0)
    if kind == "nubes":
        n = (_vnoise(x * 0.12, y * 0.2, seed) * 0.6 + _vnoise(x * 0.3, y * 0.45, seed + 2) * 0.4)
        return 2 if n > 0.62 else (1 if n < 0.38 else 0)
    if kind == "tejas":
        row = y // 4
        off = 4 if row % 2 else 0
        xx = (x + off) % 8
        if y % 4 == 3: return 1
        if xx == 0 or (y % 4 == 2 and xx in (1, 7)): return 1
        return 2 if (y % 4 == 0 and 2 <= xx <= 5) else 0
    if kind == "adoquin":
        row = y // 5
        off = 4 if row % 2 else 0
        if y % 5 == 4 or (x + off) % 9 == 8: return 1
        n = _hash01((x + off) // 9, row, seed)
        return 2 if n > 0.7 and y % 5 == 0 else 0
    return 0


@mcp.tool()
def fill_texture(name: str, texture: str, x: int = 0, y: int = 0, width: int = 0, height: int = 0,
                 base: str = "", shadow: str = "", light: str = "", seed: int = 1) -> str:
    """Rellena una zona con una textura lista: pasto, ladrillo, madera, agua, piedra, arena, nieve, tierra, nubes, tejas o adoquin.

    x, y, width, height: la zona (si width o height son 0, usa hasta el borde del lienzo).
    base, shadow y light: colores de la textura; si los dejas vacíos usa unos por defecto.
    seed: cambia el patrón al azar sin cambiar el estilo.
    """
    c = _get(name)
    kind = _norm(texture)
    if kind not in TEXTURES:
        raise ValueError("Textura no válida. Opciones: " + ", ".join(TEXTURES))
    d = TEXTURES[kind]
    cols = [_color(base or d[0]), _color(shadow or d[1]), _color(light or d[2])]
    x1 = c["w"] if width <= 0 else min(c["w"], x + width)
    y1 = c["h"] if height <= 0 else min(c["h"], y + height)
    x0, y0 = max(0, x), max(0, y)
    for yy in range(y0, y1):
        for xx in range(x0, x1):
            c["px"][yy][xx] = cols[_tex_index(kind, xx - x, yy - y, int(seed))]
    return f"Textura '{kind}' aplicada en {x1 - x0}x{y1 - y0}."


# ---------- CAPAS ----------
# Cada capa es un lienzo normal llamado "grupo/capa", así todas las herramientas de dibujo,
# deshacer y guardar funcionan sobre ella. El grupo guarda el orden, la visibilidad y la opacidad.

def _layer_canvas(group, layer):
    return f"{group}/{layer}"


def _group(group):
    if group not in layer_groups or not layer_groups[group]:
        raise ValueError(f"No existe el grupo de capas '{group}'. Crea la primera capa con new_layer.")
    return layer_groups[group]


def _find_layer(group, layer):
    for i, entry in enumerate(_group(group)):
        if entry["name"] == layer:
            return i, entry
    raise ValueError(f"El grupo '{group}' no tiene la capa '{layer}'.")


def _composite(group):
    entries = _group(group)
    first = canvases[_layer_canvas(group, entries[0]["name"])]
    w, h = first["w"], first["h"]
    out = [[(0, 0, 0, 0)] * w for _ in range(h)]
    for entry in entries:
        if not entry["visible"]:
            continue
        src = canvases[_layer_canvas(group, entry["name"])]["px"]
        op = entry["opacity"]
        for y in range(h):
            orow, srow = out[y], src[y]
            for x in range(w):
                s_ = srow[x]
                sa = s_[3] * op / 255
                if sa <= 0:
                    continue
                if sa >= 0.999:
                    orow[x] = (s_[0], s_[1], s_[2], 255)
                    continue
                d = orow[x]
                da = d[3] / 255
                oa = sa + da * (1 - sa)
                orow[x] = (
                    round((s_[0] * sa + d[0] * da * (1 - sa)) / oa),
                    round((s_[1] * sa + d[1] * da * (1 - sa)) / oa),
                    round((s_[2] * sa + d[2] * da * (1 - sa)) / oa),
                    round(oa * 255),
                )
    return w, h, out


@mcp.tool()
def new_layer(group: str, layer: str, width: int = 0, height: int = 0, background: str = "transparent",
              position: int = -1) -> str:
    """Crea una capa nueva en un grupo (el grupo se crea con su primera capa).

    La capa es un lienzo llamado 'grupo/capa': dibuja en ella con las herramientas de siempre,
    usando ese nombre completo (por ejemplo name='escena/fondo').
    width y height: solo hacen falta en la primera capa; las demás copian el tamaño.
    position: 0 = abajo del todo; -1 = arriba del todo.
    """
    if "/" in group or "/" in layer or not group or not layer:
        raise ValueError("El grupo y la capa no pueden estar vacíos ni llevar '/'.")
    entries = layer_groups.setdefault(group, [])
    if any(e["name"] == layer for e in entries):
        raise ValueError(f"Ya existe la capa '{layer}' en '{group}'.")
    if entries:
        ref = canvases[_layer_canvas(group, entries[0]["name"])]
        width, height = ref["w"], ref["h"]
    elif not (width and height):
        raise ValueError("La primera capa necesita width y height.")
    new_canvas(_layer_canvas(group, layer), int(width), int(height), background)
    entry = {"name": layer, "visible": True, "opacity": 1.0}
    pos = len(entries) if position < 0 or position > len(entries) else int(position)
    entries.insert(pos, entry)
    return f"Capa '{layer}' creada en '{group}' ({width}x{height}), posición {pos}. Dibuja con name='{_layer_canvas(group, layer)}'."


@mcp.tool()
def list_layers(group: str = "") -> str:
    """Lista las capas de un grupo (de arriba hacia abajo), o todos los grupos si no das nombre."""
    if not group:
        if not layer_groups:
            return "No hay grupos de capas."
        return "\n".join(f"{g}: {len(v)} capas" for g, v in layer_groups.items() if v) or "No hay grupos de capas."
    entries = _group(group)
    lines = []
    for e in reversed(entries):
        c = canvases[_layer_canvas(group, e["name"])]
        lines.append(f"{e['name']} ({_layer_canvas(group, e['name'])}): {c['w']}x{c['h']}, "
                     f"{'visible' if e['visible'] else 'oculta'}, opacidad {round(e['opacity'] * 100)}%")
    return "\n".join(lines)


@mcp.tool()
def set_layer(group: str, layer: str, visible: bool = True, opacity: int = 100) -> str:
    """Muestra u oculta una capa y cambia su opacidad (0 a 100)."""
    _, entry = _find_layer(group, layer)
    entry["visible"] = bool(visible)
    entry["opacity"] = max(0, min(int(opacity), 100)) / 100
    return f"Capa '{layer}': {'visible' if entry['visible'] else 'oculta'}, opacidad {round(entry['opacity'] * 100)}%."


@mcp.tool()
def move_layer(group: str, layer: str, position: int) -> str:
    """Cambia el orden de una capa. position: 0 = abajo del todo; el número más alto = arriba del todo."""
    entries = _group(group)
    i, entry = _find_layer(group, layer)
    entries.pop(i)
    pos = max(0, min(int(position), len(entries)))
    entries.insert(pos, entry)
    return f"Capa '{layer}' movida a la posición {pos}."


@mcp.tool()
def offset_layer(group: str, layer: str, dx: int = 0, dy: int = 0, wrap: bool = False) -> str:
    """Mueve el contenido de una capa dx píxeles a la derecha y dy hacia abajo (negativos: izquierda y arriba).

    wrap: si es True lo que sale por un lado vuelve a entrar por el otro; si no, queda transparente.
    """
    _find_layer(group, layer)
    name = _layer_canvas(group, layer)
    c = canvases[name]
    _push_history(name)
    w, h = c["w"], c["h"]
    old = c["px"]
    new_px = [[(0, 0, 0, 0)] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            nx, ny = x + int(dx), y + int(dy)
            if wrap:
                new_px[ny % h][nx % w] = old[y][x]
            elif 0 <= nx < w and 0 <= ny < h:
                new_px[ny][nx] = old[y][x]
    c["px"] = new_px
    return f"Capa '{layer}' movida ({dx}, {dy})."


@mcp.tool()
def delete_layer(group: str, layer: str) -> str:
    """Borra una capa. No se puede deshacer."""
    entries = _group(group)
    i, _ = _find_layer(group, layer)
    entries.pop(i)
    name = _layer_canvas(group, layer)
    canvases.pop(name, None)
    histories.pop(name, None)
    return f"Capa '{layer}' borrada de '{group}'."


@mcp.tool()
def merge_down(group: str, layer: str) -> str:
    """Une una capa con la que tiene debajo; la de arriba desaparece."""
    entries = _group(group)
    i, entry = _find_layer(group, layer)
    if i == 0:
        raise ValueError("Esa capa ya es la de abajo.")
    below = entries[i - 1]
    tmp = f"__merge_{group}"
    layer_groups[tmp] = [dict(below), dict(entry)]
    for e in layer_groups[tmp]:
        canvases[_layer_canvas(tmp, e["name"])] = canvases[_layer_canvas(group, e["name"])]
    try:
        w, h, px = _composite(tmp)
    finally:
        for e in layer_groups.pop(tmp, []):
            canvases.pop(_layer_canvas(tmp, e["name"]), None)
    target = _layer_canvas(group, below["name"])
    _push_history(target)
    canvases[target] = {"w": w, "h": h, "px": px}
    below["visible"], below["opacity"] = True, 1.0
    entries.pop(i)
    canvases.pop(_layer_canvas(group, layer), None)
    histories.pop(_layer_canvas(group, layer), None)
    return f"Capa '{layer}' unida con '{below['name']}'."


@mcp.tool()
def flatten_layers(group: str, output: str = "") -> str:
    """Junta todas las capas visibles en un solo lienzo normal (con transparencia y opacidad).

    output: nombre del lienzo resultante (por defecto, el nombre del grupo). Las capas no se borran.
    Luego puedes usar show, export_png, enhance_canvas o save_canvas sobre ese lienzo.
    """
    dest = output or group
    if "/" in dest:
        raise ValueError("El nombre del lienzo resultante no puede llevar '/'.")
    w, h, px = _composite(group)
    _push_history(dest)
    canvases[dest] = {"w": w, "h": h, "px": px}
    return f"Capas de '{group}' juntas en el lienzo '{dest}' ({w}x{h})."


@mcp.tool()
def preview_layers(group: str, scale: int = 8) -> Image:
    """Muestra las capas juntas como imagen, sin crear ningún lienzo."""
    w, h, px = _composite(group)
    scale = max(1, min(int(scale), 64, 2000 // max(w, h)))
    data = bytearray()
    for row in px:
        for col in row:
            data += bytes(col)
    img = PILImage.frombytes("RGBA", (w, h), bytes(data))
    if scale > 1:
        img = img.resize((w * scale, h * scale), PILImage.NEAREST)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Image(data=buf.getvalue(), format="png")


@mcp.tool()
def save_layers(group: str) -> str:
    """Guarda un grupo de capas: un PNG por capa y un archivo con el orden, la visibilidad y la opacidad."""
    import json
    entries = _group(group)
    g = _safe_filename(group)
    os.makedirs(SAVE_DIR, exist_ok=True)
    manifest = []
    for e in entries:
        save_canvas(_layer_canvas(group, e["name"]), f"{g}__{_safe_filename(e['name'])}")
        manifest.append({"name": e["name"], "file": f"{g}__{_safe_filename(e['name'])}",
                         "visible": e["visible"], "opacity": e["opacity"]})
    with open(os.path.join(SAVE_DIR, g + ".layers.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    return f"Grupo '{group}' guardado con {len(manifest)} capas."


@mcp.tool()
def load_layers(group: str) -> str:
    """Abre un grupo de capas guardado antes con save_layers."""
    import json
    g = _safe_filename(group)
    path = os.path.join(SAVE_DIR, g + ".layers.json")
    if not os.path.isfile(path):
        raise ValueError(f"No existe un guardado de capas llamado '{group}'.")
    with open(path, encoding="utf-8") as f:
        manifest = json.load(f)
    for e in list(layer_groups.get(group, [])):
        canvases.pop(_layer_canvas(group, e["name"]), None)
    layer_groups[group] = []
    for m in manifest:
        load_canvas(m["file"], _layer_canvas(group, m["name"]))
        layer_groups[group].append({"name": m["name"], "visible": bool(m["visible"]), "opacity": float(m["opacity"])})
    return f"Grupo '{group}' abierto con {len(manifest)} capas."


# ---------- ANIMACIÓN ----------
# Los cuadros de una animación son lienzos normales llamados "prefijo_1", "prefijo_2", ...
# Se pueden editar con cualquier herramienta y luego unir con export_gif.

def _frame_names(prefix, n):
    return [f"{prefix}_{i}" for i in range(1, n + 1)]


def _clone_px(c):
    return [row[:] for row in c["px"]]


def _store_frames(prefix, w, h, frames):
    for nm in _frame_names(prefix, len(frames)):
        histories.pop(nm, None)
    for nm, px in zip(_frame_names(prefix, len(frames)), frames):
        canvases[nm] = {"w": w, "h": h, "px": px}
    return _frame_names(prefix, len(frames))


def _check_frames(frames):
    n = int(frames)
    if not 2 <= n <= 60:
        raise ValueError("frames debe estar entre 2 y 60.")
    return n


@mcp.tool()
def palette_cycle(name: str, colors: list[str], frames: int = 0, prefix: str = "") -> str:
    """Anima con ciclo de paleta: los colores de la lista rotan de lugar en cada cuadro.

    Sirve para agua que brilla, fuego, neón o lava. Ejemplo: colors = los 4 azules del agua, en orden.
    frames: cuántos cuadros (por defecto, uno por color). prefix: nombre base de los cuadros (por defecto, el del lienzo).
    Crea los lienzos prefijo_1, prefijo_2, ... Después usa export_gif.
    """
    c = _get(name)
    cols = [_color(x) for x in colors]
    if len(cols) < 2:
        raise ValueError("Da al menos 2 colores para el ciclo.")
    n = _check_frames(frames or len(cols))
    index = {col: i for i, col in enumerate(cols)}
    out = []
    for f in range(n):
        out.append([[cols[(index[px] + f) % len(cols)] if px in index else px for px in row] for row in c["px"]])
    names = _store_frames(prefix or name, c["w"], c["h"], out)
    return f"Creados {n} cuadros: {names[0]} … {names[-1]}."


@mcp.tool()
def scroll_frames(name: str, dx: int = 1, dy: int = 0, frames: int = 8, prefix: str = "") -> str:
    """Crea cuadros con el dibujo desplazándose y dando la vuelta (nubes, agua, fondos que se mueven).

    dx y dy: píxeles que avanza en cada cuadro. Para un bucle perfecto, dx * frames debe ser el ancho del lienzo (o un divisor).
    """
    c = _get(name)
    n = _check_frames(frames)
    w, h = c["w"], c["h"]
    out = []
    for f in range(n):
        ox, oy = int(dx) * f, int(dy) * f
        out.append([[c["px"][(y - oy) % h][(x - ox) % w] for x in range(w)] for y in range(h)])
    names = _store_frames(prefix or name, w, h, out)
    return f"Creados {n} cuadros: {names[0]} … {names[-1]}."


@mcp.tool()
def wave_frames(name: str, y0: int = 0, y1: int = 0, amplitude: int = 1, wavelength: int = 8,
                frames: int = 8, prefix: str = "") -> str:
    """Crea cuadros con ondas de agua: las filas entre y0 e y1 se mueven de lado como si hubiera oleaje.

    amplitude: cuántos píxeles se mueve cada fila (1 o 2). wavelength: alto de cada onda en filas.
    y1 = 0 usa hasta el final del lienzo.
    """
    c = _get(name)
    n = _check_frames(frames)
    w, h = c["w"], c["h"]
    y1 = h if y1 <= 0 else min(h, y1)
    wl = max(2, int(wavelength))
    out = []
    for f in range(n):
        rows = []
        for y in range(h):
            row = c["px"][y]
            if int(y0) <= y < y1:
                sh = round(int(amplitude) * math.sin(2 * math.pi * (y / wl + f / n)))
                row = [row[(x - sh) % w] for x in range(w)]
            else:
                row = row[:]
            rows.append(row)
        out.append(rows)
    names = _store_frames(prefix or name, w, h, out)
    return f"Creados {n} cuadros: {names[0]} … {names[-1]}."


@mcp.tool()
def twinkle_frames(name: str, color: str, alt_color: str, frames: int = 6, chance: float = 0.3,
                   seed: int = 1, prefix: str = "") -> str:
    """Hace parpadear los píxeles de un color (estrellas, luces, luciérnagas).

    En cada cuadro, una parte de los píxeles de `color` (chance, de 0 a 1) cambian a `alt_color`.
    """
    c = _get(name)
    n = _check_frames(frames)
    a, b = _color(color), _color(alt_color)
    rng = random.Random(int(seed))
    spots = [(x, y) for y in range(c["h"]) for x in range(c["w"]) if c["px"][y][x] == a]
    phase = {s_: rng.random() for s_ in spots}
    out = []
    for f in range(n):
        px = _clone_px(c)
        for (x, y) in spots:
            if ((phase[(x, y)] + f / n) % 1.0) < max(0.0, min(1.0, float(chance))):
                px[y][x] = b
        out.append(px)
    names = _store_frames(prefix or name, c["w"], c["h"], out)
    return f"Creados {n} cuadros ({len(spots)} píxeles parpadean): {names[0]} … {names[-1]}."


@mcp.tool()
def export_gif(frames: list[str], scale: int = 8, fps: int = 8, loop: bool = True, filename: str = "") -> Image:
    """Une lienzos en una animación GIF (en el orden dado) y la devuelve como imagen.

    frames: nombres de los lienzos, por ejemplo ['agua_1', 'agua_2', 'agua_3']. Todos del mismo tamaño.
    scale: ampliación de cada píxel. fps: cuadros por segundo (1 a 30). loop: si se repite sin fin.
    También guarda una copia en la carpeta 'exports' del servidor.
    """
    if len(frames) < 2:
        raise ValueError("Un GIF necesita al menos 2 lienzos.")
    if len(frames) > 120:
        raise ValueError("Máximo 120 cuadros.")
    cs = [_get(n) for n in frames]
    w, h = cs[0]["w"], cs[0]["h"]
    if any(c["w"] != w or c["h"] != h for c in cs):
        raise ValueError("Todos los cuadros deben tener el mismo tamaño.")
    scale = max(1, min(int(scale), 64, 1000 // max(w, h)))
    fps = max(1, min(int(fps), 30))
    imgs = []
    for c in cs:
        data = bytearray()
        for row in c["px"]:
            for col in row:
                data += bytes(col)
        im = PILImage.frombytes("RGBA", (w, h), bytes(data))
        if scale > 1:
            im = im.resize((w * scale, h * scale), PILImage.NEAREST)
        imgs.append(im)
    buf = io.BytesIO()
    imgs[0].save(buf, format="GIF", save_all=True, append_images=imgs[1:], duration=round(1000 / fps),
                 loop=0 if loop else 1, disposal=2, optimize=False)
    try:
        os.makedirs("exports", exist_ok=True)
        safe = "".join(ch for ch in (filename or frames[0]) if ch.isalnum() or ch in "-_") or "animacion"
        with open(os.path.join("exports", safe + ".gif"), "wb") as f:
            f.write(buf.getvalue())
    except OSError:
        pass
    return Image(data=buf.getvalue(), format="gif")


# ---------- MEJORA DE IMAGEN (fotos, ilustraciones y hojas de sprites) ----------
# Necesita numpy y opencv-python-headless (están en requirements.txt).

def _need_cv():
    try:
        import cv2  # noqa: F401
        import numpy as np  # noqa: F401
    except ImportError as e:
        raise RuntimeError("Esta herramienta necesita numpy y opencv-python-headless: pip install -r requirements.txt") from e


def _detect_block(arr):
    """Si la imagen es un pixel art ya ampliado sin suavizar (bloques de k x k), devuelve k; si no, 1."""
    import numpy as np
    h, w = arr.shape[:2]
    for k in range(16, 1, -1):
        if h % k or w % k or h // k < 8 or w // k < 8:
            continue
        small = arr[::k, ::k]
        back = np.repeat(np.repeat(small, k, 0), k, 1)
        diff = np.abs(back.astype(np.int16) - arr.astype(np.int16)).max(-1)
        if (diff > 8).mean() < 0.01:
            return k
    return 1


def _epx(img, tol):
    """Scale2x (EPX) con tolerancia de color: sirve también con imágenes que tienen ruido o artefactos de JPEG."""
    import numpy as np
    P = img
    pad = np.pad(P, ((1, 1), (1, 1), (0, 0)), mode="edge")
    A, D = pad[:-2, 1:-1], pad[2:, 1:-1]
    C, B = pad[1:-1, :-2], pad[1:-1, 2:]
    eq = lambda x, y: np.abs(x - y).max(-1) <= tol
    e0 = np.where((eq(C, A) & ~eq(C, D) & ~eq(A, B))[..., None], A, P)
    e1 = np.where((eq(A, B) & ~eq(A, C) & ~eq(B, D))[..., None], B, P)
    e2 = np.where((eq(D, C) & ~eq(D, B) & ~eq(C, A))[..., None], C, P)
    e3 = np.where((eq(B, D) & ~eq(B, A) & ~eq(D, C))[..., None], D, P)
    h, w = P.shape[:2]
    out = np.empty((h * 2, w * 2, P.shape[2]), P.dtype)
    out[0::2, 0::2], out[0::2, 1::2], out[1::2, 0::2], out[1::2, 1::2] = e0, e1, e2, e3
    return out


def _sharpen_luma(rgb, amount, radius):
    """Afina solo la luminosidad (el color queda igual) y limita el resultado para que no salgan halos."""
    import cv2
    import numpy as np
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    L = lab[..., 0]
    blur = cv2.GaussianBlur(L, (0, 0), radius)
    sharp = L + amount * (L - blur)
    k = np.ones((3, 3), np.uint8)
    lo = cv2.erode(L, k) - 2.0
    hi = cv2.dilate(L, k) + 2.0
    lab[..., 0] = np.clip(sharp, lo, hi).clip(0, 255)
    return cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2RGB)


def _shock_smooth(rgb, scale, clean):
    """Quita lo pixelado de ilustraciones y sprites de baja resolución: suaviza los escalones con un filtro que
    respeta los bordes y luego los vuelve a afilar con un filtro de choque, que no mezcla ni cambia colores."""
    import cv2
    import numpy as np
    img = rgb.astype(np.float32)
    sc = 22 + 10 * clean
    for _ in range(3):
        img = cv2.bilateralFilter(img, 0, sc, max(1.5, 0.7 * scale))
    gray = lambda a: a @ np.array([0.299, 0.587, 0.114], np.float32)
    for _ in range(4):
        g = cv2.GaussianBlur(gray(img), (0, 0), 0.6 * scale)
        lap = cv2.Laplacian(g, cv2.CV_32F)
        sgn = np.sign(lap)[..., None]
        out = np.empty_like(img)
        for c in range(3):
            ch = img[..., c]
            gx = cv2.Sobel(ch, cv2.CV_32F, 1, 0, ksize=3) / 8
            gy = cv2.Sobel(ch, cv2.CV_32F, 0, 1, ksize=3) / 8
            out[..., c] = ch - 0.22 * sgn[..., 0] * np.hypot(gx, gy)
        lo = cv2.erode(img, np.ones((3, 3), np.uint8))
        hi = cv2.dilate(img, np.ones((3, 3), np.uint8))
        img = np.clip(out, lo, hi)
    return np.clip(img, 0, 255).astype(np.uint8)


@mcp.tool()
def enhance_image(url: str = "", image_base64: str = "", scale: int = 4, mode: str = "auto", clean: int = 1,
                  sharpness: int = 1, saturation: int = 0, filename: str = "") -> Image:
    """Mejora una imagen (foto, ilustración o hoja de sprites): la agranda, quita lo pixelado y la afina.

    No cambia la luz, el contraste ni el color: solo el detalle de los bordes (el color se conserva igual;
    saturation, de -3 a 3, es opcional si quieres moverlo). Da la imagen con url (https) o image_base64.
    scale: 2, 3, 4, 6 u 8. mode: 'auto'; 'pixel' (pixel art de verdad: lo agranda manteniendo el estilo de
    pixeles, con Scale2x); 'suave' (sprites e ilustraciones de baja resolución: quita lo pixelado y deja los
    contornos limpios); o 'foto' (agranda con Lanczos y quita ruido). clean: de 0 a 3, cuánto ruido y
    artefactos de JPEG quitar. sharpness: de 0 a 3, cuánto afinar los bordes.
    El lado más largo del resultado se limita a 8000 px. Guarda también una copia en la carpeta 'exports'.
    """
    _need_cv()
    import cv2
    import numpy as np
    if not url and not image_base64:
        raise ValueError("Da una imagen con url o image_base64.")
    raw = _fetch_https(url) if url else base64.b64decode(image_base64.split(",")[-1])
    src = PILImage.open(io.BytesIO(raw)).convert("RGBA")
    scale = int(scale)
    if scale not in (2, 3, 4, 6, 8):
        raise ValueError("scale debe ser 2, 3, 4, 6 u 8.")
    if max(src.size) * scale > 8000:
        scale = max(2, 8000 // max(src.size))
        if max(src.size) * scale > 8000:
            raise ValueError("La imagen es demasiado grande para agrandarla.")
    arr = np.array(src)
    rgb, alpha = arr[..., :3], arr[..., 3]
    clean = max(0, min(int(clean), 3))
    sharpness = max(0, min(int(sharpness), 3))
    mode = _norm(mode)
    block = _detect_block(arr)
    if block > 1:  # pixel art ya ampliado: volvemos a su tamaño real
        rgb, alpha = rgb[::block, ::block], alpha[::block, ::block]
    if mode == "auto":
        small = max(rgb.shape[:2]) <= 700
        mode = "pixel" if block > 1 else ("suave" if small else "foto")
    if mode not in ("pixel", "suave", "foto"):
        raise ValueError("mode debe ser auto, pixel, suave o foto.")
    if clean and mode == "foto":
        rgb = cv2.fastNlMeansDenoisingColored(np.ascontiguousarray(rgb), None, 2 * clean, 2 * clean, 5, 15)
    if mode == "pixel":
        tol = (6, 14, 24, 34)[clean]
        cur = rgb.astype(np.float32)
        al = alpha.astype(np.float32)[..., None]
        steps = {2: 1, 3: 2, 4: 2, 6: 3, 8: 3}[scale]
        joined = np.concatenate([cur, al], -1)
        for _ in range(steps):
            joined = _epx(joined, tol)
        cur = joined[..., :3]
        al = joined[..., 3]
        target = (src.width * scale, src.height * scale)
        if (cur.shape[1], cur.shape[0]) != target:
            cur = cv2.resize(cur, target, interpolation=cv2.INTER_AREA if cur.shape[1] > target[0] else cv2.INTER_CUBIC)
            al = cv2.resize(al, target, interpolation=cv2.INTER_LINEAR)
        rgb = np.clip(cur, 0, 255).astype(np.uint8)
        alpha = np.clip(al, 0, 255).astype(np.uint8)
    elif mode == "suave":
        size = (rgb.shape[1] * scale, rgb.shape[0] * scale)
        rgb = _shock_smooth(cv2.resize(rgb, size, interpolation=cv2.INTER_CUBIC), scale, clean)
        alpha = cv2.resize(alpha, size, interpolation=cv2.INTER_CUBIC)
    else:
        size = (rgb.shape[1] * scale, rgb.shape[0] * scale)
        rgb = cv2.resize(rgb, size, interpolation=cv2.INTER_LANCZOS4)
        alpha = cv2.resize(alpha, size, interpolation=cv2.INTER_LINEAR)
    if sharpness:
        rgb = _sharpen_luma(rgb, (0.0, 0.45, 0.8, 1.2)[sharpness], 1.0 + 0.4 * scale ** 0.5)
    sat = max(-3, min(int(saturation), 3))
    if sat:
        hls = cv2.cvtColor(rgb, cv2.COLOR_RGB2HLS).astype(np.float32)
        hls[..., 2] = np.clip(hls[..., 2] * (1 + 0.2 * sat), 0, 255)
        rgb = cv2.cvtColor(hls.astype(np.uint8), cv2.COLOR_HLS2RGB)
    out = PILImage.fromarray(np.dstack([rgb, alpha]), "RGBA")
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    try:
        os.makedirs("exports", exist_ok=True)
        safe = "".join(ch for ch in (filename or "imagen_mejorada") if ch.isalnum() or ch in "-_") or "imagen_mejorada"
        with open(os.path.join("exports", safe + ".png"), "wb") as f:
            f.write(buf.getvalue())
    except OSError:
        pass
    return Image(data=buf.getvalue(), format="png")


@mcp.tool()
def apply_light(name: str, direction: str = "top-left", strength: int = 1,
                inner_edges: bool = False, background: str = "") -> str:
    """Ilumina el dibujo desde una dirección: luz en los bordes que dan a la luz, sombra en los opuestos.

    direction: top-left, top, top-right, left, right, bottom-left, bottom,
    bottom-right (o en español: arriba-izquierda, arriba, derecha, etc.).
    strength: 1 a 3 niveles de luz/sombra.
    inner_edges: si es True, también marca los bordes entre colores distintos dentro del dibujo.
    background: color del fondo si no es transparente (ej. 'oscuros:azul_noche'); ese color
    no se ilumina y se trata como vacío, así la luz solo afecta al dibujo.
    """
    canvas = _get(name)
    bg = _color(background) if background else None
    key = direction.strip().lower()
    if key not in LIGHT_DIRECTIONS:
        raise ValueError(f"Dirección no válida. Usa: {', '.join(LIGHT_DIRECTIONS)}.")
    lx, ly = LIGHT_DIRECTIONS[key]
    strength = max(1, min(int(strength), 3))
    w, h = canvas["w"], canvas["h"]
    snap = [row[:] for row in canvas["px"]]
    toward = [c for c in {(lx, 0), (0, ly), (lx, ly)} if c != (0, 0)]
    away = [(-dx, -dy) for dx, dy in toward]

    def is_bg(col):
        return col[3] == 0 or (bg is not None and col == bg)

    def empty(x, y, ref):
        if not (0 <= x < w and 0 <= y < h):
            return False  # el borde del lienzo no cuenta como borde del dibujo
        other = snap[y][x]
        if is_bg(other):
            return True
        return inner_edges and other != ref

    changed = 0
    for y in range(h):
        for x in range(w):
            col = snap[y][x]
            if is_bg(col):
                continue
            level = 0
            if any(empty(x + dx, y + dy, col) for dx, dy in toward):
                level += strength
            if any(empty(x + dx, y + dy, col) for dx, dy in away):
                level -= strength
            if level:
                canvas["px"][y][x] = (*_shade(col, level), col[3])
                changed += 1
    return f"Luz desde {key}: {changed} píxeles iluminados u oscurecidos."


@mcp.tool()
def draw_circle(name: str, cx: int, cy: int, radius: int, color: str, filled: bool = True) -> str:
    """Dibuja un círculo (relleno o solo el borde) con centro (cx, cy)."""
    canvas = _get(name)
    col = _color(color)
    r = max(0, int(radius))
    for y in range(cy - r - 1, cy + r + 2):
        for x in range(cx - r - 1, cx + r + 2):
            d2 = (x - cx) ** 2 + (y - cy) ** 2
            inside = d2 <= (r + 0.5) ** 2
            if filled:
                ok = inside
            else:
                ok = inside and d2 > (r - 0.5) ** 2
            if ok:
                _put(canvas, x, y, col)
    return "Círculo dibujado."


@mcp.tool()
def draw_ellipse(name: str, cx: int, cy: int, rx: int, ry: int, color: str, filled: bool = True) -> str:
    """Dibuja un óvalo con radios rx (horizontal) y ry (vertical)."""
    canvas = _get(name)
    col = _color(color)
    rx, ry = max(1, int(rx)), max(1, int(ry))

    def norm(x, y):
        return ((x - cx) / (rx + 0.5)) ** 2 + ((y - cy) / (ry + 0.5)) ** 2

    for y in range(cy - ry - 1, cy + ry + 2):
        for x in range(cx - rx - 1, cx + rx + 2):
            if norm(x, y) <= 1:
                if filled or norm(x - 1, y) > 1 or norm(x + 1, y) > 1 \
                        or norm(x, y - 1) > 1 or norm(x, y + 1) > 1:
                    _put(canvas, x, y, col)
    return "Óvalo dibujado."


@mcp.tool()
def stroke_rect(name: str, x: int, y: int, width: int, height: int, color: str) -> str:
    """Dibuja solo el borde de un rectángulo (1 píxel de grosor)."""
    canvas = _get(name)
    col = _color(color)
    for xx in range(x, x + width):
        _put(canvas, xx, y, col)
        _put(canvas, xx, y + height - 1, col)
    for yy in range(y, y + height):
        _put(canvas, x, yy, col)
        _put(canvas, x + width - 1, yy, col)
    return "Borde dibujado."


@mcp.tool()
def draw_polygon(name: str, points: list[list[int]], color: str, filled: bool = True) -> str:
    """Dibuja un polígono (triángulo, estrella, etc.). points = [[x, y], [x, y], ...]."""
    canvas = _get(name)
    if len(points) < 3:
        raise ValueError("Un polígono necesita al menos 3 puntos.")
    pts = [(int(p[0]), int(p[1])) for p in points]
    col = _color(color)
    if filled:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        for y in range(min(ys), max(ys) + 1):
            for x in range(min(xs), max(xs) + 1):
                inside = False
                j = len(pts) - 1
                for i in range(len(pts)):
                    xi, yi = pts[i]
                    xj, yj = pts[j]
                    if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                        inside = not inside
                    j = i
                if inside:
                    _put(canvas, x, y, col)
    for i in range(len(pts)):
        a, b = pts[i], pts[(i + 1) % len(pts)]
        draw_line(name, a[0], a[1], b[0], b[1], color)
    return "Polígono dibujado."


@mcp.tool()
def gradient_fill(name: str, x: int, y: int, width: int, height: int, color1: str, color2: str,
                  direction: str = "vertical", steps: int = 5, dither: bool = False) -> str:
    """Rellena un rectángulo con un degradado de color1 a color2.

    direction: vertical (arriba a abajo) u horizontal (izquierda a derecha).
    steps: cuántas bandas de color (pocas se ven más 'pixel art', 2 a 16).
    dither: si es True, mezcla las bandas con tramado en cuadrícula.
    """
    canvas = _get(name)
    c1, c2 = _color(color1), _color(color2)
    steps = max(2, min(int(steps), 16))
    vertical = _norm(direction) in ("vertical", "v")
    bayer = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]
    span = (height if vertical else width) or 1
    for yy in range(height):
        for xx in range(width):
            t = (yy if vertical else xx) / max(1, span - 1)
            pos = t * (steps - 1)
            if dither:
                pos += (bayer[(y + yy) % 4][(x + xx) % 4] / 16 - 0.5)
            band = min(steps - 1, max(0, round(pos)))
            k = band / (steps - 1)
            col = tuple(round(c1[i] + (c2[i] - c1[i]) * k) for i in range(4))
            _put(canvas, x + xx, y + yy, col)
    return "Degradado aplicado."


@mcp.tool()
def replace_color(name: str, old: str, new: str) -> str:
    """Cambia todos los píxeles de un color por otro (por ejemplo, para cambiar el color de una prenda)."""
    canvas = _get(name)
    o, n = _color(old), _color(new)
    count = 0
    for y in range(canvas["h"]):
        for x in range(canvas["w"]):
            if canvas["px"][y][x] == o:
                canvas["px"][y][x] = n
                count += 1
    return f"{count} píxeles cambiados."


@mcp.tool()
def outline_sprite(name: str, color: str, background: str = "", diagonals: bool = False) -> str:
    """Dibuja un contorno de 1 píxel alrededor del sprite, por fuera.

    background: color del fondo si no es transparente. diagonals: incluye esquinas.
    Deja 1 píxel libre alrededor del dibujo para que el contorno quepa.
    """
    canvas = _get(name)
    col = _color(color)
    bg = _color(background) if background else None
    w, h = canvas["w"], canvas["h"]

    def is_bg(c):
        return c[3] == 0 or (bg is not None and c == bg)

    snap = [row[:] for row in canvas["px"]]
    neigh = [(1, 0), (-1, 0), (0, 1), (0, -1)]
    if diagonals:
        neigh += [(1, 1), (-1, -1), (1, -1), (-1, 1)]
    count = 0
    for y in range(h):
        for x in range(w):
            if not is_bg(snap[y][x]):
                continue
            for dx, dy in neigh:
                nx, ny = x + dx, y + dy
                if 0 <= nx < w and 0 <= ny < h and not is_bg(snap[ny][nx]) and snap[ny][nx] != col:
                    canvas["px"][y][x] = col
                    count += 1
                    break
    return f"Contorno dibujado: {count} píxeles."


@mcp.tool()
def flip_canvas(name: str, axis: str = "horizontal") -> str:
    """Voltea el dibujo: horizontal (espejo izquierda-derecha) o vertical (arriba-abajo)."""
    canvas = _get(name)
    if _norm(axis) in ("horizontal", "h"):
        canvas["px"] = [row[::-1] for row in canvas["px"]]
    else:
        canvas["px"] = canvas["px"][::-1]
    return "Dibujo volteado."


@mcp.tool()
def rotate_canvas(name: str, quarter_turns: int = 1) -> str:
    """Gira el dibujo 90 grados en sentido del reloj, las veces indicadas (1, 2 o 3)."""
    canvas = _get(name)
    for _ in range(int(quarter_turns) % 4):
        px = canvas["px"]
        canvas["px"] = [list(r) for r in zip(*px[::-1])]
        canvas["w"], canvas["h"] = canvas["h"], canvas["w"]
    return f"Girado. Tamaño ahora {canvas['w']}x{canvas['h']}."


@mcp.tool()
def duplicate_canvas(name: str, new_name: str) -> str:
    """Copia un lienzo con otro nombre. Sirve para hacer cuadros de animación."""
    canvas = _get(name)
    canvases[new_name] = {
        "w": canvas["w"],
        "h": canvas["h"],
        "px": [row[:] for row in canvas["px"]],
    }
    return f"Lienzo '{new_name}' creado como copia de '{name}'."


@mcp.tool()
def paste_canvas(source: str, target: str, x: int = 0, y: int = 0) -> str:
    """Pega un lienzo (sprite) sobre otro en la posición (x, y). Los píxeles transparentes no tapan nada."""
    src, dst = _get(source), _get(target)
    for yy in range(src["h"]):
        for xx in range(src["w"]):
            col = src["px"][yy][xx]
            if col[3] > 0:
                _put(dst, x + xx, y + yy, col)
    return f"'{source}' pegado sobre '{target}' en ({x}, {y})."


@mcp.tool()
def spritesheet(names: list[str], scale: int = 8, columns: int = 0, gap: int = 1) -> Image:
    """Junta varios lienzos (cuadros de animación) en una sola hoja de sprites PNG.

    columns: cuántos por fila (0 = todos en una fila). gap: píxeles de separación.
    """
    if not names:
        raise ValueError("Indica al menos un lienzo.")
    items = [_get(n) for n in names]
    scale = max(1, min(int(scale), 32))
    gap = max(0, int(gap))
    cols = int(columns) if columns and columns > 0 else len(items)
    rows = -(-len(items) // cols)
    cw = max(c["w"] for c in items)
    ch = max(c["h"] for c in items)
    sheet = PILImage.new("RGBA", (cols * (cw + gap) - gap, rows * (ch + gap) - gap), (0, 0, 0, 0))
    for i, c in enumerate(items):
        frame = PILImage.new("RGBA", (c["w"], c["h"]))
        for yy, row in enumerate(c["px"]):
            for xx, col in enumerate(row):
                frame.putpixel((xx, yy), col)
        sheet.paste(frame, ((i % cols) * (cw + gap), (i // cols) * (ch + gap)))
    sheet = sheet.resize((sheet.width * scale, sheet.height * scale), PILImage.NEAREST)
    buf = io.BytesIO()
    sheet.save(buf, format="PNG")
    return Image(data=buf.getvalue(), format="png")


@mcp.tool()
def show(name: str, scale: int = 16) -> Image:
    """Devuelve el lienzo como imagen PNG ampliada (scale = tamaño de cada píxel)."""
    canvas = _get(name)
    # La imagen de salida no pasa de 2000 px por lado: en lienzos grandes la ampliación baja sola.
    limit = max(1, 2000 // max(canvas["w"], canvas["h"]))
    scale = max(1, min(int(scale), 64, limit))
    data = bytearray()
    for row in canvas["px"]:
        for col in row:
            data += bytes(col)
    img = PILImage.frombytes("RGBA", (canvas["w"], canvas["h"]), bytes(data))
    if scale > 1:
        img = img.resize((canvas["w"] * scale, canvas["h"] * scale), PILImage.NEAREST)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Image(data=buf.getvalue(), format="png")


class _TokenAuth:
    """Pide una contraseña (token) en cada petición: cabecera 'Authorization: Bearer ...' o '?token=...' en la dirección."""

    def __init__(self, app, token):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        auth = dict(scope["headers"]).get(b"authorization", b"").decode()
        given = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not given:
            given = urllib.parse.parse_qs(scope.get("query_string", b"").decode()).get("token", [""])[0]
        if not hmac.compare_digest(given.encode(), self.token):
            body = b'{"error":"unauthorized"}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def _content_to_json(result):
    """Convierte la respuesta de una herramienta (texto o imagen) a JSON simple."""
    content = result[0] if isinstance(result, tuple) else getattr(result, "content", result)
    out = []
    for c in content:
        kind = getattr(c, "type", "text")
        if kind == "image":
            out.append({"type": "image", "mimeType": getattr(c, "mimeType", "image/png"), "data": c.data})
        else:
            out.append({"type": "text", "text": getattr(c, "text", str(c))})
    return out


def _build_rest(app):
    """Agrega una interfaz HTTP normal (JSON) para IAs que no hablan MCP: /api/tools, /api/call y /openapi.json."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    async def tools(request: Request):
        listing = []
        for tl in await mcp.list_tools():
            schema = getattr(tl, "inputSchema", None) or getattr(tl, "input_schema", None) or {}
            listing.append({"name": tl.name, "description": tl.description or "", "input_schema": schema})
        return JSONResponse({"tools": listing})

    async def call(request: Request):
        try:
            body = await request.json()
            name, args = body["tool"], body.get("arguments", {}) or {}
        except Exception:
            return JSONResponse({"error": 'Envía JSON así: {"tool": "nombre", "arguments": {...}}'}, status_code=400)
        try:
            result = await mcp.call_tool(name, args)
        except Exception as e:  # herramienta inexistente o argumentos inválidos
            return JSONResponse({"error": str(e)}, status_code=400)
        is_error = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
        return JSONResponse({"is_error": is_error, "content": _content_to_json(result)}, status_code=400 if is_error else 200)

    async def openapi(request: Request):
        base = str(request.base_url).rstrip("/")
        return JSONResponse({
            "openapi": "3.1.0",
            "info": {"title": "Pixel Art", "version": "1.0", "description": "Herramientas de pixel art. Primero GET /api/tools para ver todas."},
            "servers": [{"url": base}],
            "paths": {
                "/api/tools": {"get": {"operationId": "listTools", "summary": "Lista las herramientas y sus argumentos",
                                       "responses": {"200": {"description": "Lista de herramientas"}}}},
                "/api/call": {"post": {"operationId": "callTool", "summary": "Ejecuta una herramienta",
                                       "requestBody": {"required": True, "content": {"application/json": {"schema": {
                                           "type": "object", "required": ["tool"],
                                           "properties": {"tool": {"type": "string"}, "arguments": {"type": "object"}}}}}},
                                       "responses": {"200": {"description": "Resultado: texto e imágenes en base64"}}}},
            },
        })

    app.add_route("/api/tools", tools, methods=["GET"])
    app.add_route("/api/call", call, methods=["POST"])
    app.add_route("/openapi.json", openapi, methods=["GET"])
    return app


def _http_app(sse=False):
    if sse:
        try:
            return mcp.sse_app(host="0.0.0.0")
        except TypeError:
            return mcp.sse_app()
    try:
        return mcp.streamable_http_app(host="0.0.0.0")
    except TypeError:
        return mcp.streamable_http_app()


if __name__ == "__main__":
    import sys

    # Modos: python server.py            -> HTTP (por defecto)
    #        python server.py --stdio    -> para apps locales (Claude Desktop, Cursor, Cline, VS Code...)
    #        python server.py --sse      -> HTTP con SSE, para clientes antiguos
    mode = "stdio" if "--stdio" in sys.argv else ("sse" if "--sse" in sys.argv else os.environ.get("PIXEL_TRANSPORT", "http"))
    if mode == "stdio":
        mcp.run(transport="stdio")
        raise SystemExit
    port = int(os.environ.get("PORT", "8000"))
    token = os.environ.get("PIXEL_TOKEN", "clavepixel123")
    import uvicorn

    app = _build_rest(_http_app(sse=(mode == "sse")))
    if token:
        app = _TokenAuth(app, token)
    else:
        print("AVISO: sin PIXEL_TOKEN el servidor no tiene contraseña. Define PIXEL_TOKEN antes de publicarlo.")
    uvicorn.run(app, host="0.0.0.0", port=port)
