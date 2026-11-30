"""Deteksi bulatan jawaban pada citra templat kosong.

Tag komentar: #thresholding, #morfologi, #kontur, #hough, #penyaringan,
#grid-deteksi, dan #huruf.

Tahapan:
- grayscale dan Gaussian blur
- thresholding (Otsu atau nilai manual)
- THRESH_BINARY_INV agar tinta menjadi putih
- findContours + filter luas, circularity, dan aspect ratio
- pengurutan grid: baris = nomor soal, kolom = opsi
"""
import math

import cv2
import numpy as np


def _cluster_1d(items, key, tolerance):
    """Kelompokkan item berdasarkan jarak nilai (1 dimensi)."""
    ordered = sorted(items, key=lambda item: item[key])
    clusters = []
    for item in ordered:
        if not clusters or abs(item[key] - clusters[-1][-1][key]) > tolerance:
            clusters.append([item])
        else:
            clusters[-1].append(item)
    return clusters


def _divisors(value):
    return [number for number in range(1, min(6, value) + 1) if value % number == 0]


def _deduplicate(candidates):
    candidates = sorted(candidates, key=lambda item: item["area"], reverse=True)
    kept = []
    for candidate in candidates:
        duplicate = False
        for other in kept:
            distance = math.hypot(candidate["x"] - other["x"], candidate["y"] - other["y"])
            if distance < max(candidate["radius"], other["radius"]) * 0.9:
                duplicate = True
                break
        if not duplicate:
            kept.append(candidate)
    return kept


#penyaringan — Buang kandidat yang ukurannya jauh dari ukuran dominan bulatan.
def _filter_dominant_size(candidates, tolerance=0.35):
    """Buang kandidat yang ukurannya jauh dari kelompok ukuran dominan.

    Bulatan jawaban berukuran seragam dan jumlahnya paling banyak. Logo, huruf
    berongga pada kop surat, atau ornamen lain biasanya jauh lebih kecil/besar
    sehingga dapat disaring dengan histogram radius.
    """
    if len(candidates) < 6:
        return candidates
    radii = np.array([item["radius"] for item in candidates], dtype=float)
    low = float(radii.min())
    high = float(radii.max())
    if high - low < 1e-6:
        return candidates
    median = float(np.median(radii))
    bin_width = max(1.0, median * 0.15)
    bins = max(1, int(math.ceil((high - low) / bin_width)))
    histogram, edges = np.histogram(radii, bins=bins, range=(low, high + 1e-6))
    peak = int(np.argmax(histogram))
    center = float((edges[peak] + edges[peak + 1]) / 2.0)
    lower = center * (1.0 - tolerance)
    upper = center * (1.0 + tolerance)
    kept = [item for item in candidates if lower <= item["radius"] <= upper]
    if len(kept) < max(6, int(len(candidates) * 0.3)):
        return candidates
    return kept


#hough — Cadangan deteksi bulatan memakai HoughCircles bila kontur kurang lengkap.
def _hough_candidates(gray, params, permissive=False, param2=None):
    """Cadangan deteksi bulatan memakai HoughCircles.

    Radius minimum/maksimum diperkirakan dari luas bulatan pada parameter,
    lalu transformasi Hough mencari pusat yang memiliki banyak tepi lingkaran.
    Mode ``permissive`` menurunkan ambang untuk foto ponsel yang cincinnya putus.
    """
    estimated_min = max(4, int(round(math.sqrt(float(params.get("min_area", 120)) / math.pi) * 0.6)))
    estimated_max = max(estimated_min + 2, int(round(math.sqrt(float(params.get("max_area", 4000)) / math.pi) * 1.1)))
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    if permissive:
        #hough — Foto ponsel sering membuat cincin putus-putus, jadi ambang
        #        diturunkan; grid reguler di bawah yang membuang kandidat liar.
        min_distance = max(7, int(round(estimated_min * 1.4)))
        param1 = 80
        param2 = int(param2 or 11)
        min_radius = max(3, estimated_min)
        max_radius = max(min_radius + 2, min(25, estimated_max))
    else:
        min_distance = max(12, estimated_min * 1.8)
        param1 = 100
        param2 = int(param2 or 24)
        min_radius = estimated_min
        max_radius = estimated_max
    circles = cv2.HoughCircles(
        blur,
        cv2.HOUGH_GRADIENT,
        dp=1.2,
        minDist=min_distance,
        param1=param1,
        param2=param2,
        minRadius=min_radius,
        maxRadius=max_radius,
    )
    candidates = []
    if circles is None:
        return candidates
    for x, y, radius in np.round(circles[0]).astype("float32"):
        candidates.append(
            {
                "x": float(x),
                "y": float(y),
                "radius": float(radius),
                "area": float(math.pi * radius * radius),
                "source": "hough",
            }
        )
    return candidates


def _letter_glyphs(image_bgr, params):
    """Kumpulkan glyph huruf kecil untuk lembar tanpa bulatan cetak."""
    gray = (
        cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        if image_bgr.ndim == 3
        else image_bgr.copy()
    )
    block_size = int(params.get("adaptive_block_size", 31) or 31)
    if block_size % 2 == 0:
        block_size += 1
    block_size = max(3, block_size)
    adaptive_c = int(params.get("adaptive_c", 15) or 0)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    binary = cv2.adaptiveThreshold(
        blur,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        block_size,
        adaptive_c,
    )
    contours, hierarchy = cv2.findContours(
        binary, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
    )
    hierarchy = hierarchy[0] if hierarchy is not None else []
    height, width = gray.shape[:2]
    glyphs = []
    for index, contour in enumerate(contours):
        #huruf — Pada citra biner (tinta=putih), kedalaman genap adalah kontur
        #        tinta; kedalaman ganjil adalah rongga kertas (lubang huruf/sel).
        depth = 0
        parent = int(hierarchy[index][3]) if index < len(hierarchy) else -1
        while parent != -1:
            depth += 1
            parent = int(hierarchy[parent][3]) if parent < len(hierarchy) else -1
        if depth % 2 == 1:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        cx, cy = x + w / 2.0, y + h / 2.0
        if not (0.05 * width < cx < 0.98 * width and 0.10 * height < cy < 0.95 * height):
            continue
        if w < 2 or h < 2 or w > 80 or h > 80:
            continue
        glyphs.append(
            {
                "x": float(cx),
                "y": float(cy),
                "radius": max(w, h) / 2.0,
                "area": max(float(cv2.contourArea(contour)), 1.0),
                "source": "letter",
            }
        )
    glyphs.sort(key=lambda item: item["y"])
    return glyphs


#huruf — Lembar tanpa bulatan dibaca dari baris huruf A-E yang dikelompokkan
#         memakai jarak vertikal, lalu dipisah per blok.
def _letter_line_rows(image_bgr, n_options, n_blocks, params):
    """Deteksi baris huruf opsi pada lembar yang tidak punya bulatan cetak.

    Lembar seperti ini hanya mencetak huruf A-E, lalu mahasiswa melingkari
    huruf. Nomor soal dipisahkan dari kolom jawaban oleh celah horizontal
    terbesar pada tiap baris, sehingga tiap blok menyisakan tepat n_options
    huruf jawaban.
    """
    glyphs = _letter_glyphs(image_bgr, params)
    clusters = []
    for glyph in glyphs:
        if not clusters or glyph["y"] - clusters[-1][-1]["y"] > 6:
            clusters.append([glyph])
        else:
            clusters[-1].append(glyph)

    target = n_blocks * n_options
    rows = []
    for cluster in clusters:
        cluster.sort(key=lambda item: item["x"])
        if len(cluster) < target:
            continue
        gaps = np.diff([item["x"] for item in cluster])
        if len(gaps) == 0:
            continue
        median_gap = float(np.median(gaps))
        min_block_gap = max(1.5 * median_gap, 0.05 * image_bgr.shape[1])
        splits = []
        for index in np.argsort(gaps)[::-1]:
            if len(splits) >= n_blocks - 1:
                break
            if gaps[index] > min_block_gap:
                splits.append(int(index))
        if len(splits) != n_blocks - 1:
            continue
        splits.sort()
        segments, start = [], 0
        for split in splits:
            segments.append(cluster[start : split + 1])
            start = split + 1
        segments.append(cluster[start:])

        cells, valid = [], True
        for segment in segments:
            if len(segment) < n_options:
                valid = False
                break
            cells.extend(segment[-n_options:])
        if valid:
            rows.append(cells)
    return rows


def _order_letter_grid(image_bgr, n_questions, n_options, blocks_to_try, params):
    """Susun huruf A-E menjadi grid soal x opsi (fallback lembar tanpa bulatan)."""
    for blocks in blocks_to_try:
        if blocks <= 0 or n_questions % blocks != 0:
            continue
        rows_per_block = n_questions // blocks
        rows = _letter_line_rows(image_bgr, n_options, blocks, params)
        if len(rows) < rows_per_block:
            continue
        selected = _select_row_grid(
            rows, n_questions, n_options, blocks, 7.0
        )
        if selected is None:
            continue
        bubbles = _build_from_rows(selected, n_questions, n_options, blocks)
        if bubbles is None or len(bubbles) != n_questions * n_options:
            continue

        ys = [float(np.mean([item["y"] for item in row])) for row in selected]
        gaps = np.diff(ys)
        row_step = float(np.median(gaps)) if len(gaps) else 0.0
        column_steps = []
        for block in range(blocks):
            columns = []
            for row in selected:
                ordered = sorted(row, key=lambda item: item["x"])
                chunk = ordered[block * n_options : (block + 1) * n_options]
                columns.append([item["x"] for item in chunk])
            medians = np.median(np.array(columns, dtype=float), axis=0)
            column_steps.extend(np.diff(medians).tolist())
        min_step = min(column_steps) if column_steps else row_step
        radius = max(6.0, min(row_step * 0.5, min_step * 0.42))
        for bubble in bubbles:
            bubble["radius"] = float(radius)
        return bubbles, blocks
    return None, None


def _fit_variable_letter_blocks(
    image_bgr, n_options, n_blocks=None, expected_questions=None, params=None
):
    """Susun huruf jawaban walau tinggi blok tidak sama (mis. 20+20+10)."""
    params = params or {}
    glyphs = _letter_glyphs(image_bgr, params)
    if not glyphs:
        return None

    clusters = []
    for glyph in glyphs:
        if not clusters or glyph["y"] - clusters[-1][-1]["y"] > 6:
            clusters.append([glyph])
        else:
            clusters[-1].append(glyph)
    clusters = [
        sorted(cluster, key=lambda item: item["x"])
        for cluster in clusters
        if len(cluster) >= n_options
    ]
    if len(clusters) < 3:
        return None

    def split_row(cluster, blocks):
        gaps = np.diff([item["x"] for item in cluster])
        if len(gaps) == 0:
            return None
        median_gap = float(np.median(gaps))
        min_block_gap = max(1.5 * median_gap, 0.05 * image_bgr.shape[1])
        splits = []
        for index in np.argsort(gaps)[::-1]:
            if len(splits) >= blocks - 1:
                break
            if gaps[index] > min_block_gap:
                splits.append(int(index))
        if len(splits) != blocks - 1:
            return None
        splits.sort()
        segments, start = [], 0
        for split in splits:
            segments.append(cluster[start : split + 1])
            start = split + 1
        segments.append(cluster[start:])
        if any(len(segment) < n_options for segment in segments):
            return None
        return [segment[-n_options:] for segment in segments]

    blocks_to_try = [int(n_blocks)] if n_blocks else [1, 2, 3, 4]
    candidates = sorted(clusters, key=len, reverse=True)[:6]
    best = None
    for blocks in blocks_to_try:
        reference = None
        for cluster in candidates:
            segments = split_row(cluster, blocks)
            if segments is not None:
                reference = segments
                break
        if reference is None:
            continue
        positions = [sorted(item["x"] for item in segment) for segment in reference]
        column_steps = []
        for block_positions in positions:
            column_steps.extend(np.diff(block_positions).tolist())
        step = float(np.median(column_steps)) if column_steps else 20.0
        if step <= 0:
            continue
        x_tolerance = max(8.0, step * 0.35)

        block_rows = [[] for _ in range(blocks)]
        matched = 0
        for cluster in clusters:
            row_y = float(np.median([item["y"] for item in cluster]))
            for block_index, block_positions in enumerate(positions):
                chosen = []
                for x in block_positions:
                    picked = None
                    best_distance = None
                    for item in cluster:
                        if abs(item["x"] - x) > x_tolerance:
                            continue
                        distance = abs(item["x"] - x)
                        if best_distance is None or distance < best_distance:
                            best_distance = distance
                            picked = item
                    chosen.append(picked)
                found = sum(1 for item in chosen if item is not None)
                if found < max(2, n_options - 1):
                    continue
                matched += found
                block_rows[block_index].append((row_y, chosen))

        rows_per_block = [len(rows) for rows in block_rows]
        total_rows = sum(rows_per_block)
        if total_rows < 5:
            continue
        if expected_questions is not None and total_rows != expected_questions:
            continue
        total_cells = total_rows * n_options
        coverage = matched / float(max(1, total_cells))
        if coverage < 0.50:
            continue

        row_ys = []
        for rows in block_rows:
            ys = [row_y for row_y, _ in rows]
            row_ys.extend(np.diff(ys).tolist())
        row_step = float(np.median(row_ys)) if row_ys else step
        min_step = min(column_steps) if column_steps else step
        radius = max(6.0, min(row_step * 0.5, min_step * 0.42))

        bubbles = []
        question_no = 0
        for block_index, rows in enumerate(block_rows):
            rows.sort(key=lambda row: row[0])
            for row_index, (row_y, chosen) in enumerate(rows):
                question_no += 1
                for option_index, x in enumerate(positions[block_index]):
                    picked = chosen[option_index]
                    bubble_x = float(picked["x"]) if picked is not None else float(x)
                    bubble_y = float(picked["y"]) if picked is not None else row_y
                    bubbles.append(
                        {
                            "question_no": question_no,
                            "option_index": option_index,
                            "option_label": chr(ord("A") + option_index),
                            "x": bubble_x,
                            "y": bubble_y,
                            "radius": float(radius),
                            "row_index": row_index,
                            "block_index": block_index,
                        }
                    )
        if len(bubbles) != total_rows * n_options:
            continue
        score = (matched, total_rows, coverage)
        if best is None or score > best[0]:
            best = (score, bubbles, blocks, rows_per_block)

    if best is None:
        return None
    return best[1], best[2], best[3]


#kontur — Deteksi utama: grayscale -> threshold -> CLOSE -> kontur berlubang.
def detect_bubble_candidates(image_bgr, params):
    """Deteksi bulatan jawaban dari citra templat kosong.

    Tahapannya: grayscale -> Gaussian blur -> threshold (Otsu/manual) ->
    morfologi close -> ``findContours``. Kontur disaring berdasarkan luas, rasio
    bounding box, circularity, dan keberadaan lubang (cincin), lalu pusatnya
    dihitung dengan image moments. HoughCircles dipakai sebagai cadangan.
    """
    if image_bgr is None:
        raise ValueError("Citra templat tidak dapat dibaca.")

    gray = (
        cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        if image_bgr.ndim == 3
        else image_bgr.copy()
    )
    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    manual_threshold = int(params.get("detect_threshold", 0) or 0)
    if manual_threshold > 0:
        threshold_value = manual_threshold
        _, binary = cv2.threshold(
            blur, threshold_value, 255, cv2.THRESH_BINARY_INV
        )
    else:
        threshold_value, binary = cv2.threshold(
            blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
        )
        threshold_value = float(threshold_value)

    #morfologi — Tutup celah kecil pada garis lingkaran agar kontur lebih utuh.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=1)

    area_scale = (gray.shape[0] * gray.shape[1]) / float(1131 * 1600)
    min_area = max(8.0, float(params.get("min_area", 120)) * max(0.35, area_scale))
    max_area = max(min_area + 10.0, float(params.get("max_area", 4000)) * max(0.35, area_scale))
    min_circularity = float(params.get("circularity", 0.60))

    contours, hierarchy = cv2.findContours(
        closed, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
    )
    hierarchy = hierarchy[0] if hierarchy is not None else []

    candidates = []
    for index, contour in enumerate(contours):
        area = cv2.contourArea(contour)
        if area < min_area or area > max_area:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if w < 6 or h < 6:
            continue
        aspect = w / float(h)
        if not (0.62 <= aspect <= 1.62):
            continue
        #penyaringan — Sel tabel mengisi ~90-100% bounding box; bulatan hanya ~78%.
        if area / float(w * h) > 0.87:
            continue
        perimeter = cv2.arcLength(contour, True)
        if perimeter <= 0:
            continue
        circularity = 4.0 * math.pi * area / (perimeter * perimeter)
        if circularity < min_circularity:
            continue
        has_hole = (
            index < len(hierarchy)
            and len(hierarchy[index]) > 2
            and hierarchy[index][2] != -1
        )
        if not has_hole:
            #penyaringan — Bulatan jawaban pada lembar kosong berupa cincin (punya lubang).
            continue
        moments = cv2.moments(contour)
        if abs(moments["m00"]) < 1e-6:
            cx, cy = x + w / 2.0, y + h / 2.0
        else:
            cx = moments["m10"] / moments["m00"]
            cy = moments["m01"] / moments["m00"]
        radius = (w + h) / 4.0
        candidates.append(
            {
                "x": float(cx),
                "y": float(cy),
                "radius": float(radius),
                "area": float(area),
                "circularity": float(circularity),
                "source": "contour",
            }
        )

    candidates = _deduplicate(candidates)

    #hough — Fallback bila filter kontur terlalu ketat atau kualitas gambar rendah.
    if len(candidates) < 10:
        hough = _deduplicate(_hough_candidates(gray, params))
        if len(hough) > len(candidates):
            candidates = hough

    #penyaringan — Seragamkan ukuran: abaikan logo/huruf kop surat yang ikut terdeteksi.
    candidates = _filter_dominant_size(candidates)

    preview = image_bgr.copy()
    for candidate in candidates:
        cv2.circle(
            preview,
            (int(candidate["x"]), int(candidate["y"])),
            int(candidate["radius"]),
            (0, 170, 0) if candidate["source"] == "contour" else (200, 120, 0),
            2,
            cv2.LINE_AA,
        )

    debug = {
        "grayscale": gray,
        "blur": blur,
        "binary": binary,
        "threshold": closed,
        "candidates": preview,
        "threshold_value": threshold_value,
        "min_area": min_area,
        "max_area": max_area,
    }
    return candidates, debug


def _build_from_rows(rows, n_questions, n_options, n_blocks):
    rows_per_block = n_questions // n_blocks
    if len(rows) != rows_per_block:
        return None
    if any(len(row) != n_blocks * n_options for row in rows):
        return None

    bubbles = []
    for row_index, row in enumerate(rows):
        ordered = sorted(row, key=lambda item: item["x"])
        for block in range(n_blocks):
            chunk = ordered[block * n_options : (block + 1) * n_options]
            question_no = block * rows_per_block + row_index + 1
            for option_index, candidate in enumerate(chunk):
                bubbles.append(
                    {
                        "question_no": question_no,
                        "option_index": option_index,
                        "option_label": chr(ord("A") + option_index),
                        "x": candidate["x"],
                        "y": candidate["y"],
                        "radius": candidate["radius"],
                        "row_index": row_index,
                        "block_index": block,
                    }
                )
    return bubbles


def _row_y(row):
    return float(np.mean([item["y"] for item in row]))


def _row_xs(row):
    return sorted(float(item["x"]) for item in row)


#grid-deteksi — Pastikan baris membentuk grid rapi dan berjarak seragam.
def _grid_consistent(window, x_tolerance):
    """Pastikan sekumpulan baris membentuk grid yang rapi dan berjarak seragam."""
    if not window:
        return False
    reference = _row_xs(window[0])
    for row in window[1:]:
        xs = _row_xs(row)
        if len(xs) != len(reference):
            return False
        for expected, actual in zip(reference, xs):
            if abs(expected - actual) > x_tolerance:
                return False
    ys = [_row_y(row) for row in window]
    gaps = [ys[index + 1] - ys[index] for index in range(len(ys) - 1)]
    if gaps:
        if min(gaps) <= 0:
            return False
        mean_gap = float(np.mean(gaps))
        if max(gaps) / min(gaps) > 1.6:
            return False
        if (max(gaps) - min(gaps)) > max(8.0, mean_gap * 0.4):
            return False
    return True


def _grid_score(window):
    ys = [_row_y(row) for row in window]
    gaps = np.diff(ys)
    if len(gaps) == 0:
        return 0.0
    mean_gap = float(np.mean(gaps))
    if mean_gap <= 0:
        return float("inf")
    return float(np.std(gaps) / mean_gap)


#grid-deteksi — Pilih subset baris yang membentuk grid jawaban, abaikan kop surat.
def _select_row_grid(rows, n_questions, n_options, blocks, radius_tolerance):
    """Pilih subset baris yang membentuk grid jawaban, abaikan baris kop surat."""
    if blocks <= 0 or n_questions % blocks != 0:
        return None
    target = blocks * n_options
    rows_per_block = n_questions // blocks
    valid = [row for row in rows if len(row) == target]
    if len(valid) < rows_per_block:
        return None
    valid.sort(key=_row_y)
    x_tolerance = max(8.0, radius_tolerance * 1.2)
    best = None
    for start in range(len(valid) - rows_per_block + 1):
        window = valid[start : start + rows_per_block]
        if not _grid_consistent(window, x_tolerance):
            continue
        score = _grid_score(window)
        if best is None or score < best[0]:
            best = (score, window)
    return best[1] if best is not None else None


def _order_by_rows(candidates, n_questions, n_options, blocks_to_try, radius_tolerance):
    rows = _cluster_1d(candidates, "y", radius_tolerance)
    for blocks in blocks_to_try:
        selected = _select_row_grid(
            rows, n_questions, n_options, blocks, radius_tolerance
        )
        if selected is None:
            continue
        bubbles = _build_from_rows(selected, n_questions, n_options, blocks)
        if bubbles is not None and len(bubbles) == n_questions * n_options:
            return bubbles, blocks, rows
    return None, None, rows


def _build_from_columns(columns, n_questions, n_options, n_blocks, radius_tolerance):
    rows_per_block = n_questions // n_blocks
    bubbles = []
    for block in range(n_blocks):
        block_columns = columns[block * n_options : (block + 1) * n_options]
        block_candidates = [item for column in block_columns for item in column]
        rows = _cluster_1d(block_candidates, "y", radius_tolerance)
        if len(rows) != rows_per_block:
            return None
        if any(len(row) != n_options for row in rows):
            return None
        for row_index, row in enumerate(rows):
            ordered = sorted(row, key=lambda item: item["x"])
            question_no = block * rows_per_block + row_index + 1
            for option_index, candidate in enumerate(ordered):
                bubbles.append(
                    {
                        "question_no": question_no,
                        "option_index": option_index,
                        "option_label": chr(ord("A") + option_index),
                        "x": candidate["x"],
                        "y": candidate["y"],
                        "radius": candidate["radius"],
                        "row_index": row_index,
                        "block_index": block,
                    }
                )
    return bubbles


def _column_x(column):
    return float(np.mean([item["x"] for item in column]))


def _select_column_grid(columns, n_questions, n_options, blocks, radius_tolerance):
    """Pilih subset kolom yang membentuk grid jawaban."""
    if blocks <= 0 or n_questions % blocks != 0:
        return None
    rows_per_block = n_questions // blocks
    target = blocks * n_options
    valid = [column for column in columns if len(column) == rows_per_block]
    if len(valid) < target:
        return None
    valid.sort(key=_column_x)
    y_tolerance = max(8.0, radius_tolerance * 1.2)
    best = None
    for start in range(len(valid) - target + 1):
        window = valid[start : start + target]
        xs = [_column_x(column) for column in window]
        gaps = np.diff(xs)
        if len(gaps) and (min(gaps) <= 0 or max(gaps) / min(gaps) > 3.0):
            continue
        reference = sorted(float(item["y"]) for item in window[0])
        consistent = True
        for column in window[1:]:
            ys = sorted(float(item["y"]) for item in column)
            if len(ys) != len(reference) or any(
                abs(expected - actual) > y_tolerance
                for expected, actual in zip(reference, ys)
            ):
                consistent = False
                break
        if not consistent:
            continue
        score = float(np.std(gaps) / np.mean(gaps)) if len(gaps) else 0.0
        if best is None or score < best[0]:
            best = (score, window)
    return best[1] if best is not None else None


def _order_by_columns(candidates, n_questions, n_options, blocks_to_try, radius_tolerance):
    columns = _cluster_1d(candidates, "x", radius_tolerance)
    for blocks in blocks_to_try:
        selected = _select_column_grid(
            columns, n_questions, n_options, blocks, radius_tolerance
        )
        if selected is None:
            continue
        bubbles = _build_from_columns(
            selected, n_questions, n_options, blocks, radius_tolerance
        )
        if bubbles is not None and len(bubbles) == n_questions * n_options:
            return bubbles, blocks, columns
    return None, None, columns


def _row_window(candidates, rows_needed, tolerance):
    """Pilih deretan baris yang paling rapat dan berjarak paling seragam."""
    rows = _cluster_1d(candidates, "y", max(5.0, tolerance * 0.85))
    rows = [row for row in rows if len(row) >= 2]
    rows.sort(key=lambda row: float(np.median([item["y"] for item in row])))
    if len(rows) < rows_needed:
        return None

    best = None
    for start in range(len(rows) - rows_needed + 1):
        window = rows[start : start + rows_needed]
        ys = [float(np.median([item["y"] for item in row])) for row in window]
        gaps = np.diff(ys)
        if len(gaps) == 0 or float(np.min(gaps)) <= 0:
            continue
        mean_gap = float(np.mean(gaps))
        if mean_gap < 4.0:
            continue
        irregularity = float(np.std(gaps) / mean_gap)
        if irregularity > 0.35:
            continue
        density = sum(len(row) for row in window) / float(rows_needed)
        score = density - irregularity * 40.0
        if best is None or score > best[0]:
            best = (score, window, ys)
    return best


def _split_column_segments(centers, n_blocks, n_options):
    """Bagi kolom menjadi beberapa blok pada celah horizontal terbesar."""
    if not centers:
        return None
    if n_blocks <= 1 or len(centers) < n_blocks:
        return [(0, len(centers) - 1)]

    min_columns = max(2, n_options - 2)
    segments = [(0, len(centers) - 1)]
    gaps = sorted(
        (
            (centers[index + 1] - centers[index], index)
            for index in range(len(centers) - 1)
        ),
        reverse=True,
    )
    for _, index in gaps:
        if len(segments) >= n_blocks:
            break
        for position, (start, end) in enumerate(segments):
            if start <= index < end:
                if index + 1 - start >= min_columns and end - index >= min_columns:
                    segments[position : position + 1] = [
                        (start, index),
                        (index + 1, end),
                    ]
                break
    return segments if len(segments) == n_blocks else None


def _fit_column_lattice(centers, counts, start, end, n_options, rows_needed):
    """Cari deret kolom berjarak tetap; kolom yang hilang ikut diperkirakan."""
    indexes = list(range(start, end + 1))
    if not indexes:
        return None
    min_support = max(2, int(round(rows_needed * 0.10)))
    anchors = [index for index in indexes if counts[index] >= min_support] or indexes

    best = None
    for anchor_index in anchors:
        anchor = centers[anchor_index]
        steps = set()
        for index in indexes:
            if index == anchor_index:
                continue
            distance = abs(centers[index] - anchor)
            if distance < 4:
                continue
            for multiple in range(1, n_options):
                step = distance / float(multiple)
                if 6.0 <= step <= 140.0:
                    steps.add(step)

        for step in steps:
            positions = [anchor - step * offset for offset in range(n_options)]
            if min(positions) < -1:
                continue
            local_tolerance = max(6.0, step * 0.30)
            support = 0
            matched = 0
            snapped = []
            for position in positions:
                hit_count = 0
                hit_center = position
                for index in indexes:
                    if abs(centers[index] - position) <= local_tolerance:
                        if counts[index] > hit_count:
                            hit_count = counts[index]
                            hit_center = centers[index]
                support += hit_count
                if hit_count:
                    matched += 1
                snapped.append(hit_center)
            if matched < max(2, n_options - 2):
                continue
            score = (support, matched)
            if best is None or score > best[0]:
                best = (score, snapped, matched)
    return best


def _build_from_lattice(ys, lattices, candidates, n_questions, n_options, n_blocks):
    """Bentuk bulatan dari grid reguler, termasuk sel yang tidak terdeteksi."""
    rows_per_block = n_questions // n_blocks
    if len(ys) != rows_per_block or len(lattices) != n_blocks:
        return None, 0, []

    rows_gaps = np.diff(ys)
    row_step = float(np.median(rows_gaps)) if len(rows_gaps) else 0.0
    if row_step <= 0:
        return None, 0, []
    y_tolerance = max(6.0, row_step * 0.35)
    radii = [item["radius"] for item in candidates]
    default_radius = float(np.median(radii)) if radii else 8.0

    bubbles = []
    matched_cells = 0
    matched_radii = []
    for block, lattice in enumerate(lattices):
        positions = lattice["positions"]
        step = lattice["step"]
        x_tolerance = max(6.0, step * 0.30)
        column_radii = []
        for x in positions:
            nearby = [
                item["radius"]
                for item in candidates
                if abs(item["x"] - x) <= x_tolerance
            ]
            column_radii.append(
                float(np.median(nearby)) if nearby else default_radius
            )

        for row_index, row_y in enumerate(ys):
            question_no = block * rows_per_block + row_index + 1
            for option_index, x in enumerate(positions):
                chosen = None
                best_distance = None
                for item in candidates:
                    if abs(item["x"] - x) > x_tolerance:
                        continue
                    if abs(item["y"] - row_y) > y_tolerance:
                        continue
                    distance = math.hypot(item["x"] - x, item["y"] - row_y)
                    if best_distance is None or distance < best_distance:
                        best_distance = distance
                        chosen = item
                if chosen is not None:
                    matched_cells += 1
                    matched_radii.append(chosen["radius"])
                    bubble_x = chosen["x"]
                    bubble_y = chosen["y"]
                    radius = chosen["radius"]
                else:
                    bubble_x = x
                    bubble_y = row_y
                    radius = column_radii[option_index]
                bubbles.append(
                    {
                        "question_no": question_no,
                        "option_index": option_index,
                        "option_label": chr(ord("A") + option_index),
                        "x": float(bubble_x),
                        "y": float(bubble_y),
                        "radius": float(radius),
                        "row_index": row_index,
                        "block_index": block,
                    }
                )
    return bubbles, matched_cells, matched_radii


def fit_bubble_grid(candidates, n_questions, n_options, n_blocks=None):
    """Susun kandidat menjadi grid soal x opsi, toleran terhadap sel hilang.

    Kandidat Hough pada foto ponsel jarang lengkap. Fungsi ini mencari deret
    baris dan kolom yang berjarak tetap, lalu mengisi sel kosong dari jarak
    tersebut. Kembalikan (bubbles, jumlah_blok, jumlah_sel_terdeteksi).
    """
    expected = n_questions * n_options
    if not candidates:
        return None, None, 0

    radii = [item["radius"] for item in candidates]
    median_radius = float(np.median(radii)) if radii else 8.0
    tolerance = max(7.0, median_radius * 1.35)
    if n_blocks:
        blocks_to_try = [int(n_blocks)]
    else:
        blocks_to_try = _divisors(n_questions)

    best = None
    for blocks in blocks_to_try:
        if blocks <= 0 or n_questions % blocks != 0:
            continue
        rows_needed = n_questions // blocks
        window = _row_window(candidates, rows_needed, tolerance)
        if window is None:
            continue
        _, rows, ys = window

        selected = [
            item
            for item in candidates
            if any(abs(item["y"] - row_y) <= max(5.0, tolerance * 0.85) for row_y in ys)
        ]
        clusters = _cluster_1d(selected, "x", max(5.0, tolerance * 0.75))
        clusters = [cluster for cluster in clusters if len(cluster) >= 2]
        clusters.sort(key=lambda cluster: float(np.mean([item["x"] for item in cluster])))
        if len(clusters) < n_options:
            continue
        centers = [float(np.mean([item["x"] for item in cluster])) for cluster in clusters]
        counts = [len(cluster) for cluster in clusters]

        segments = _split_column_segments(centers, blocks, n_options)
        if segments is None:
            continue

        #grid-deteksi — Tiap blok wajib punya hampir semua kolom opsi yang terdukung.
        required_columns = n_options if n_options <= 4 else n_options - 1
        lattices = []
        matched_columns = 0
        for start, end in segments:
            fit = _fit_column_lattice(
                centers, counts, start, end, n_options, rows_needed
            )
            if fit is None or fit[2] < required_columns:
                lattices = None
                break
            _, positions, matched = fit
            ordered_positions = sorted(positions)
            step = (
                (ordered_positions[-1] - ordered_positions[0]) / (n_options - 1)
                if n_options > 1
                else 0.0
            )
            lattices.append({"positions": ordered_positions, "step": step})
            matched_columns += matched
        if lattices is None:
            continue
        if matched_columns < blocks * required_columns:
            continue

        row_gaps = np.diff(ys)
        row_step = float(np.median(row_gaps)) if len(row_gaps) else 0.0
        if row_step <= 0:
            continue

        bubbles, matched_cells, matched_radii = _build_from_lattice(
            ys, lattices, candidates, n_questions, n_options, blocks
        )
        if bubbles is None or len(bubbles) != expected:
            continue
        #penyaringan — Cincin bulatan harus cukup besar dibanding jarak baris.
        #              Huruf/hiasan kecil tidak akan lolos ambang ini.
        if matched_cells < int(expected * 0.55):
            continue
        if matched_radii and float(np.median(matched_radii)) < row_step * 0.12:
            continue

        score = (matched_cells, matched_columns)
        if best is None or score > best[0]:
            best = (score, bubbles, blocks)
    if best is None:
        return None, None, 0
    return best[1], best[2], best[0][0]


def _fit_variable_blocks(candidates, n_options, n_blocks=None, expected_questions=None):
    """Susun grid jawaban walau tiap blok tidak sama tinggi.

    Lembar nyata kadang membagi soal menjadi blok 20 + 20 + 10, sehingga
    jumlah soal tidak habis dibagi jumlah blok. Fungsi ini memisahkan kolom
    per blok, menghitung baris pada masing-masing blok, lalu memberi nomor
    soal berurutan dari blok kiri ke kanan.

    Kembalikan ``dict`` berisi bubbles, jumlah blok, dan jumlah baris tiap
    blok, atau ``None`` bila grid belum cukup yakin.
    """
    if not candidates:
        return None
    radii = [item["radius"] for item in candidates]
    median_radius = float(np.median(radii)) if radii else 8.0
    tolerance = max(7.0, median_radius * 1.35)
    columns = _cluster_1d(candidates, "x", max(5.0, tolerance * 0.75))
    columns = [column for column in columns if len(column) >= 2]
    columns.sort(key=lambda column: float(np.mean([item["x"] for item in column])))
    if len(columns) < n_options:
        return None
    centers = [float(np.mean([item["x"] for item in column])) for column in columns]
    counts = [len(column) for column in columns]

    blocks_to_try = [int(n_blocks)] if n_blocks else [1, 2, 3, 4]
    best = None
    for blocks in blocks_to_try:
        segments = _split_column_segments(centers, blocks, n_options)
        if segments is None:
            continue
        rows_needed = max(counts)
        cells = []
        matched = 0
        rows_per_block = []
        valid = True
        for block_index, (start, end) in enumerate(segments):
            n_columns = end - start + 1
            if n_columns < n_options:
                valid = False
                break
            if n_columns == n_options:
                #grid-deteksi — Tidak ada kolom nomor soal tambahan.
                positions = centers[start : end + 1]
            elif n_columns == n_options + 1:
                #grid-deteksi — Kolom paling kiri umumnya nomor soal, bukan opsi.
                positions = centers[start + 1 : end + 1]
            else:
                fit = _fit_column_lattice(
                    centers, counts, start, end, n_options, rows_needed
                )
                if fit is None or fit[2] < max(2, n_options - 1):
                    valid = False
                    break
                positions = sorted(fit[1])
            if len(positions) < n_options:
                valid = False
                break
            steps = np.diff(positions)
            step = float(np.median(steps)) if len(steps) else 0.0
            if step <= 0:
                valid = False
                break
            x_tolerance = max(6.0, step * 0.30)
            block_candidates = [
                item
                for item in candidates
                if any(abs(item["x"] - x) <= x_tolerance for x in positions)
            ]
            if not block_candidates:
                valid = False
                break
            rows = _cluster_1d(
                block_candidates, "y", max(5.0, tolerance * 0.85)
            )
            min_cells = max(2, (n_options + 1) // 2)
            rows = [row for row in rows if len(row) >= min_cells]
            rows.sort(key=lambda row: float(np.median([item["y"] for item in row])))
            if len(rows) < 2:
                valid = False
                break
            row_ys = [float(np.median([item["y"] for item in row])) for row in rows]
            y_gaps = np.diff(row_ys)
            y_step = float(np.median(y_gaps)) if len(y_gaps) else step
            y_tolerance = max(6.0, y_step * 0.35)
            block_cells = []
            for row_index, (row, row_y) in enumerate(zip(rows, row_ys)):
                for option_index, x in enumerate(positions):
                    chosen = None
                    best_distance = None
                    for item in row:
                        if abs(item["x"] - x) > x_tolerance:
                            continue
                        if abs(item["y"] - row_y) > y_tolerance:
                            continue
                        distance = math.hypot(item["x"] - x, item["y"] - row_y)
                        if best_distance is None or distance < best_distance:
                            best_distance = distance
                            chosen = item
                    if chosen is not None:
                        matched += 1
                        bubble = {
                            "x": float(chosen["x"]),
                            "y": float(chosen["y"]),
                            "radius": float(chosen["radius"]),
                        }
                    else:
                        bubble = {
                            "x": float(x),
                            "y": float(row_y),
                            "radius": float(median_radius),
                        }
                    bubble.update(
                        {
                            "option_index": option_index,
                            "option_label": chr(ord("A") + option_index),
                            "row_index": row_index,
                            "block_index": block_index,
                        }
                    )
                    block_cells.append(bubble)
            cells.append(block_cells)
            rows_per_block.append(len(rows))

        if not valid:
            continue
        total_rows = sum(rows_per_block)
        if total_rows < 5:
            continue
        if expected_questions is not None and total_rows != expected_questions:
            continue
        total_cells = total_rows * n_options
        coverage = matched / float(max(1, total_cells))
        if coverage < 0.55:
            continue

        bubble_list = []
        question_no = 0
        for block_cells in cells:
            block_cells.sort(
                key=lambda item: (item["row_index"], item["option_index"])
            )
            for bubble in block_cells:
                if bubble["option_index"] == 0:
                    question_no += 1
                bubble["question_no"] = question_no
                bubble_list.append(bubble)

        score = (matched, total_rows, coverage)
        if best is None or score > best[0]:
            best = (score, bubble_list, blocks, rows_per_block, coverage)

    if best is None:
        return None
    return {
        "bubbles": best[1],
        "n_blocks": best[2],
        "rows_per_block": best[3],
        "matched": best[0][0],
        "coverage": best[4],
    }


def _suggest_layout(candidates, n_options):
    """Tebak susunan soal dari grid kandidat bila input pengguna meleset."""
    result = _fit_variable_blocks(candidates, n_options)
    if result is None:
        return None
    return {
        "n_questions": sum(result["rows_per_block"]),
        "n_blocks": result["n_blocks"],
        "rows_per_block": result["rows_per_block"],
        "matched": result["matched"],
    }


def _ring_profile_score(gray, bubbles, bins=72):
    """Ukur kemerataan tinta melingkar pada tiap sel grid.

    Cincin bulatan cetak mengelilingi pusat sel, sedangkan huruf/hiasan hanya
    menutupi sebagian arah. Nilai mendekati 1 berarti cincin cukup merata.
    """
    if gray is None or not bubbles:
        return 1.0
    image = gray if gray.ndim == 2 else cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    height, width = image.shape[:2]
    angles = np.linspace(0.0, 2.0 * math.pi, bins, endpoint=False)
    cos_a = np.cos(angles)
    sin_a = np.sin(angles)
    scores = []
    for bubble in bubbles:
        radius = max(2.5, float(bubble["radius"]))
        samples = []
        for scale in (0.85, 1.0, 1.15):
            xs = np.clip(
                np.round(bubble["x"] + cos_a * radius * scale).astype(int), 0, width - 1
            )
            ys = np.clip(
                np.round(bubble["y"] + sin_a * radius * scale).astype(int), 0, height - 1
            )
            samples.append(255.0 - image[ys, xs].astype(float))
        profile = np.maximum.reduce(samples)
        median = float(np.median(profile))
        if median <= 1.0:
            scores.append(0.0)
            continue
        low = float(np.percentile(profile, 10))
        scores.append(max(0.0, min(1.0, low / median)))
    return float(np.median(scores))


def order_bubbles(candidates, n_questions, n_options, n_blocks=None):
    """Susun kandidat bulatan menjadi grid soal x opsi."""
    expected = n_questions * n_options
    result = {
        "bubbles": [],
        "expected": expected,
        "detected": len(candidates),
        "n_blocks": n_blocks,
        "strategy": None,
        "warnings": [],
        "rows_info": None,
    }
    if not candidates:
        result["warnings"].append(
            "Tidak ada bulatan yang terdeteksi. Turunkan threshold atau luas minimum."
        )
        return result

    radii = [item["radius"] for item in candidates]
    median_radius = float(np.median(radii)) if radii else 10.0
    radius_tolerance = max(7.0, median_radius * 1.35)

    if n_blocks:
        blocks_to_try = [int(n_blocks)]
    else:
        blocks_to_try = _divisors(n_questions)

    bubbles, used_blocks, rows = _order_by_rows(
        candidates, n_questions, n_options, blocks_to_try, radius_tolerance
    )
    strategy = "rows" if bubbles else None
    if bubbles is None:
        bubbles, used_blocks, columns = _order_by_columns(
            candidates, n_questions, n_options, blocks_to_try, radius_tolerance
        )
        strategy = "columns" if bubbles else None
        if bubbles is None:
            row_lengths = sorted({len(row) for row in rows})
            result["rows_info"] = row_lengths
            result["warnings"].append(
                f"Terdeteksi {len(candidates)} bulatan, seharusnya {expected}. "
                "Pola baris/kolom belum sesuai."
            )
            if row_lengths:
                result["warnings"].append(
                    "Jumlah bulatan per baris yang terdeteksi: "
                    + ", ".join(str(value) for value in row_lengths)
                    + f". Seharusnya kelipatan {n_options}."
                )
            result["warnings"].append(
                "Coba atur threshold, luas minimum, luas maksimum, atau circularity."
            )
            return result

    result["bubbles"] = bubbles
    result["n_blocks"] = used_blocks
    result["strategy"] = strategy
    if len(bubbles) != expected:
        result["warnings"].append(
            f"Jumlah bulatan tidak sesuai ({len(bubbles)} dari {expected})."
        )
    return result


def render_preview(
    image_bgr, bubbles, candidates=None, marker_positions=None, draw_labels=True
):
    preview = image_bgr.copy()
    if candidates and not bubbles:
        for candidate in candidates:
            cv2.circle(
                preview,
                (int(candidate["x"]), int(candidate["y"])),
                int(candidate["radius"]),
                (0, 160, 220),
                2,
                cv2.LINE_AA,
            )

    for bubble in bubbles:
        center = (int(round(bubble["x"])), int(round(bubble["y"])))
        radius = int(round(bubble["radius"]))
        cv2.circle(preview, center, radius, (0, 170, 0), 2, cv2.LINE_AA)
        if draw_labels:
            cv2.putText(
                preview,
                bubble["option_label"],
                (center[0] - max(4, radius // 2), center[1] + max(4, radius // 2)),
                cv2.FONT_HERSHEY_SIMPLEX,
                max(0.3, radius / 34.0),
                (0, 130, 0),
                1,
                cv2.LINE_AA,
            )

    if draw_labels:
        seen = set()
        for bubble in bubbles:
            key = (bubble["block_index"], bubble["row_index"])
            if key in seen:
                continue
            seen.add(key)
            first = min(
                (item for item in bubbles if (item["block_index"], item["row_index"]) == key),
                key=lambda item: item["x"],
            )
            cv2.putText(
                preview,
                str(bubble["question_no"]),
                (int(first["x"] - first["radius"] - 24), int(first["y"] + 4)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.42,
                (150, 40, 40),
                1,
                cv2.LINE_AA,
            )

    if marker_positions:
        for marker in marker_positions:
            cv2.drawMarker(
                preview,
                (int(marker["x"]), int(marker["y"])),
                (180, 0, 180),
                cv2.MARKER_CROSS,
                18,
                2,
            )

    cv2.rectangle(preview, (0, 0), (preview.shape[1] - 1, preview.shape[0] - 1), (220, 220, 220), 1)
    return preview


def detect_template(image_bgr, n_questions, n_options, n_blocks, params):
    """Pipeline lengkap deteksi templat dan pengurutan grid.

    Kandidat bulatan dikumpulkan, lalu diurutkan menjadi grid A-E per soal.
    Jika grid reguler tidak lengkap, sistem mencoba blok tinggi berbeda,
    HoughCircles, lalu Hough longgar dan melengkapi sel yang hilang dari
    pola jarak baris/kolom. ``cell_mode`` menandai apakah jawaban berupa
    bulatan cetak atau hanya huruf opsi.
    """
    expected = n_questions * n_options
    candidates, debug = detect_bubble_candidates(image_bgr, params)
    ordered = order_bubbles(candidates, n_questions, n_options, n_blocks)
    cell_mode = "bubble"
    mark_gain = 1.0

    #grid-deteksi — Blok boleh tidak sama tinggi (mis. 20 + 20 + 10). Susun per
    #               blok dulu, lalu pakai bila grid lama tidak utuh atau tinggi
    #               bloknya berbeda.
    variable = _fit_variable_blocks(
        candidates, n_options, n_blocks, expected_questions=n_questions
    )
    if variable is not None:
        uneven_rows = len(set(variable["rows_per_block"])) > 1
        if len(ordered["bubbles"]) < expected or uneven_rows:
            ordered = {
                "bubbles": variable["bubbles"],
                "expected": expected,
                "detected": len(candidates),
                "n_blocks": variable["n_blocks"],
                "strategy": "grid",
                "warnings": [],
                "rows_info": variable["rows_per_block"],
            }

    if ordered["bubbles"] and _ring_profile_score(debug["grayscale"], ordered["bubbles"]) < 0.25:
        ordered["bubbles"] = []
        ordered["strategy"] = None

    #hough — Bila kontur gagal membentuk grid, coba kandidat HoughCircles.
    if len(ordered["bubbles"]) < expected:
        hough = _filter_dominant_size(
            _deduplicate(_hough_candidates(debug["grayscale"], params))
        )
        alternative = order_bubbles(hough, n_questions, n_options, n_blocks)
        if len(alternative["bubbles"]) > len(ordered["bubbles"]):
            candidates = hough
            ordered = alternative

    #hough — Foto ponsel sering membuat sebagian cincin tidak terdeteksi.
    #        Kumpulkan kandidat longgar lalu paskan grid reguler; sel hilang
    #        diisi dari jarak baris/kolom yang sudah terdeteksi.
    if len(ordered["bubbles"]) < expected:
        best_grid = None
        best_variable = None
        pools = []
        strict_hough = _filter_dominant_size(
            _deduplicate(_hough_candidates(debug["grayscale"], params))
        )
        if strict_hough:
            pools.append(_deduplicate(candidates + strict_hough))
        for threshold in (11, 9):
            extra = _filter_dominant_size(
                _deduplicate(
                    _hough_candidates(
                        debug["grayscale"],
                        params,
                        permissive=True,
                        param2=threshold,
                    )
                )
            )
            if extra:
                pools.append(_deduplicate(candidates + extra))
        for pool in pools:
            variable = _fit_variable_blocks(
                pool, n_options, n_blocks, expected_questions=n_questions
            )
            if variable is not None and (
                best_variable is None
                or variable["matched"] > best_variable[0]["matched"]
            ):
                best_variable = (variable, pool)

            grid_bubbles, grid_blocks, grid_matched = fit_bubble_grid(
                pool, n_questions, n_options, n_blocks
            )
            if not grid_bubbles:
                continue
            #penyaringan — Lembar huruf juga membentuk grid. Pastikan tinta tiap
            #              sel benar-benar cincin, bukan glyph huruf.
            if _ring_profile_score(debug["grayscale"], grid_bubbles) < 0.25:
                continue
            if best_grid is None or grid_matched > best_grid[0]:
                best_grid = (grid_matched, grid_bubbles, grid_blocks, pool)
        if best_variable is not None and (
            best_grid is None
            or len(set(best_variable[0]["rows_per_block"])) > 1
        ):
            variable, pool = best_variable
            ordered = {
                "bubbles": variable["bubbles"],
                "expected": expected,
                "detected": len(pool),
                "n_blocks": variable["n_blocks"],
                "strategy": "grid",
                "warnings": [],
                "rows_info": variable["rows_per_block"],
            }
            candidates = pool
        elif best_grid is not None:
            _, grid_bubbles, grid_blocks, pool = best_grid
            ordered = {
                "bubbles": grid_bubbles,
                "expected": expected,
                "detected": len(pool),
                "n_blocks": grid_blocks,
                "strategy": "grid",
                "warnings": [],
                "rows_info": None,
            }
            candidates = pool

    #huruf — Lembar tanpa bulatan (mis. hanya huruf A-E) memakai huruf sebagai
    #        sel jawaban. Rasio tinta diperbesar karena lingkaran pensil tidak
    #        pernah sepadat bulatan yang dihitamkan.
    if len(ordered["bubbles"]) < expected:
        blocks_to_try = (
            [int(n_blocks)] if n_blocks else _divisors(n_questions)
        )
        #huruf — Blok lembar huruf juga bisa tidak rata (20+20+10). Coba susunan
        #        per blok dulu; bila sama, pakai jalur lama agar perilaku tidak berubah.
        letter_rows = None
        variable_letters = _fit_variable_letter_blocks(
            image_bgr,
            n_options,
            n_blocks,
            expected_questions=n_questions,
            params=params,
        )
        if variable_letters is not None and len(set(variable_letters[2])) > 1:
            letter_bubbles, used_blocks, letter_rows = variable_letters
        else:
            letter_bubbles, used_blocks = _order_letter_grid(
                image_bgr, n_questions, n_options, blocks_to_try, params
            )
            if not letter_bubbles and variable_letters is not None:
                letter_bubbles, used_blocks, letter_rows = variable_letters
        if letter_bubbles:
            ordered = {
                "bubbles": letter_bubbles,
                "expected": expected,
                "detected": len(letter_bubbles),
                "n_blocks": used_blocks,
                "strategy": "letters",
                "warnings": [],
                "rows_info": letter_rows,
            }
            cell_mode = "letter"
            mark_gain = 2.5

    success = len(ordered["bubbles"]) == expected
    if not success:
        suggestion = _suggest_layout(candidates, n_options)
        if suggestion is None:
            #huruf — Lembar huruf tidak punya kandidat bulatan, jadi tebak susunan
            #        langsung dari glyph hurufnya.
            variable_letters = _fit_variable_letter_blocks(
                image_bgr, n_options, None, expected_questions=None, params=params
            )
            if variable_letters is not None:
                _, _, letter_rows = variable_letters
                suggestion = {
                    "n_questions": sum(letter_rows),
                    "n_blocks": len(letter_rows),
                    "rows_per_block": letter_rows,
                }
        if suggestion:
            wrong_questions = suggestion["n_questions"] != n_questions
            wrong_blocks = bool(n_blocks) and suggestion["n_blocks"] != int(n_blocks)
            if wrong_questions or wrong_blocks:
                rows = suggestion.get("rows_per_block") or []
                detail = " + ".join(str(value) for value in rows)
                block_info = f"{suggestion['n_blocks']} blok"
                if detail:
                    block_info += f": {detail} soal"
                if wrong_questions and wrong_blocks:
                    target = "jumlah soal dan blok"
                elif wrong_blocks:
                    target = "jumlah blok"
                else:
                    target = "jumlah soal"
                ordered["warnings"].append(
                    f"Lembar ini tampaknya berisi {suggestion['n_questions']} soal × "
                    f"{n_options} opsi ({block_info}). "
                    f"Sesuaikan {target} pada formulir lalu klik Deteksi Ulang."
                )

    preview = render_preview(
        image_bgr,
        ordered["bubbles"],
        candidates,
        draw_labels=cell_mode != "letter",
    )
    return {
        "candidates": candidates,
        "debug": debug,
        "preview": preview,
        "cell_mode": cell_mode,
        "mark_gain": mark_gain,
        **ordered,
        "success": success,
    }
