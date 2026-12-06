"""
Visor 3D Interactivo en Tiempo Real (Stark 3D Viewport) para J.A.R.V.I.S.
Soporta vista previa 3D incrustada en 'Image to model (CAD)' e 'Image to model (Trippo 3d)'
con rotación orbital 360° (clic izquierdo), zoom (rueda), paneo (clic derecho), auto-giro,
rejilla de piso en perspectiva 3D, gizmo de ejes XYZ y ventana dedicada de Pantalla Completa.
"""

import os
import math
import time
import logging
import tkinter as tk
import customtkinter as ctk
import numpy as np
import trimesh
from PIL import Image, ImageDraw, ImageTk

logger = logging.getLogger("viewer_3d")


class MeshRenderData:
    """Estructura precalculada para renderizado 3D ultrarrápido (60-120 FPS) con soporte de texturas/colores y aristas CAD."""

    def __init__(self, filepath: str, up_axis: str = "auto"):
        self.filepath = filepath
        self.name = os.path.splitext(os.path.basename(filepath))[0]

        loaded = trimesh.load(filepath, force="mesh")
        if isinstance(loaded, trimesh.Scene):
            loaded = loaded.dump(concatenate=True)
        if not isinstance(loaded, trimesh.Trimesh) or len(loaded.faces) == 0:
            raise ValueError(f"No se encontraron caras 3D válidas en '{os.path.basename(filepath)}'.")

        mesh: trimesh.Trimesh = loaded.copy()

        # Detect up-axis: CAD models (.stl or accompanied by .step) use Z-up; standalone glTF/Tripo .glb use Y-up
        sibling_step = os.path.splitext(filepath)[0] + ".step"
        ext = os.path.splitext(filepath)[1].lower()
        if up_axis == "auto":
            if ext == ".stl" or os.path.exists(sibling_step):
                self.up_axis = "Z"
            else:
                self.up_axis = "Y"
        else:
            self.up_axis = up_axis.upper()

        verts = np.asarray(mesh.vertices, dtype=np.float32)
        if self.up_axis == "Y":
            # Convert Y-up (X right, Y up, Z front) -> internal Z-up (X right, Y depth, Z up)
            verts = np.column_stack([verts[:, 0], -verts[:, 2], verts[:, 1]])

        # Extract true dimensions before normalizing scale
        mins = verts.min(axis=0)
        maxs = verts.max(axis=0)
        self.extents = maxs - mins  # (width_x, depth_y, height_z)
        self.total_faces = int(len(mesh.faces))
        self.total_verts = int(len(verts))

        # Center X/Y at 0 and center Z around 0 while recording floor z_floor
        center = (mins + maxs) * 0.5
        span = float(max(self.extents[0], self.extents[1], self.extents[2], 1e-4))
        self.scale_norm = 2.0 / span
        norm_verts = (verts - center) * self.scale_norm
        self.floor_z = float(norm_verts[:, 2].min())

        # Extract base RGB face colors (supports textured Tripo3D GLBs via to_color() and uniform CAD meshes)
        base_face_rgb = self._extract_face_colors(mesh)
        self.is_cad_style = (ext == ".stl") or os.path.exists(sibling_step)

        faces = np.asarray(mesh.faces, dtype=np.int32)

        # Build fast interactive LOD (~3000 faces) + high-res idle LOD (~8500 faces)
        self.verts = norm_verts
        self.faces_fast, self.colors_fast, self.normals_fast = self._build_lod(norm_verts, faces, base_face_rgb, max_tris=3000)
        self.faces_hq, self.colors_hq, self.normals_hq = self._build_lod(norm_verts, faces, base_face_rgb, max_tris=8500)

        # Extract sharp CAD feature edges (> 24 deg crease angle) for crisp technical silhouette
        self.sharp_edges = self._extract_sharp_edges(mesh, norm_verts)

    @staticmethod
    def _extract_face_colors(mesh: trimesh.Trimesh) -> np.ndarray:
        n_f = len(mesh.faces)
        default_cad = np.tile(np.array([48, 195, 228], dtype=np.float32), (n_f, 1))
        try:
            vis = mesh.visual
            if vis is None:
                return default_cad
            if getattr(vis, "kind", None) == "texture":
                vis = vis.to_color()
            if hasattr(vis, "face_colors") and vis.face_colors is not None and len(vis.face_colors) == n_f:
                fc = np.asarray(vis.face_colors[:, :3], dtype=np.float32)
                # Replace default dull gray [102,102,102] / [200,200,200] STL colors with Stark metallic cyan
                if np.std(fc) < 2.0 and np.mean(np.std(fc, axis=1)) < 2.0:
                    return default_cad
                return fc
            if hasattr(vis, "vertex_colors") and vis.vertex_colors is not None and len(vis.vertex_colors) == len(mesh.vertices):
                vc = np.asarray(vis.vertex_colors[:, :3], dtype=np.float32)
                fc = vc[mesh.faces].mean(axis=1)
                if np.std(fc) < 2.0 and np.mean(np.std(fc, axis=1)) < 2.0:
                    return default_cad
                return fc
        except Exception as ex:
            logger.debug(f"Color extraction fallback: {ex}")
        return default_cad

    @staticmethod
    def _build_lod(verts: np.ndarray, faces: np.ndarray, face_rgb: np.ndarray, max_tris: int):
        n_f = len(faces)
        if n_f > max_tris:
            # Deterministic stride sampling biased by triangle area so small noise triangles don't dominate
            v0 = verts[faces[:, 0]]
            v1 = verts[faces[:, 1]]
            v2 = verts[faces[:, 2]]
            areas = np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
            keep_idx = np.argsort(areas)[-max_tris:]
            f_sub = faces[keep_idx]
            c_sub = face_rgb[keep_idx]
        else:
            f_sub = faces
            c_sub = face_rgb

        p0 = verts[f_sub[:, 0]]
        p1 = verts[f_sub[:, 1]]
        p2 = verts[f_sub[:, 2]]
        raw_n = np.cross(p1 - p0, p2 - p0)
        norms = np.linalg.norm(raw_n, axis=1, keepdims=True)
        normals = raw_n / np.maximum(norms, 1e-8)
        return f_sub, c_sub, normals

    @staticmethod
    def _extract_sharp_edges(mesh: trimesh.Trimesh, norm_verts: np.ndarray) -> np.ndarray:
        try:
            mask = mesh.face_adjacency_angles > np.deg2rad(24.0)
            edges = mesh.face_adjacency_edges[mask]
            if len(edges) > 1800:
                edges = edges[:: max(1, len(edges) // 1800)]
            return np.asarray(edges, dtype=np.int32)
        except Exception:
            return np.empty((0, 2), dtype=np.int32)

    def flip_up_axis(self):
        """Cycles Z-up <-> Y-up orientation in place if a model was authored in another axis."""
        # Rotate +90 deg around X: (x, y, z) -> (x, -z, y)
        v = self.verts
        self.verts = np.column_stack([v[:, 0], -v[:, 2], v[:, 1]]).astype(np.float32)
        self.floor_z = float(self.verts[:, 2].min())
        for attr_n in ("normals_fast", "normals_hq"):
            n = getattr(self, attr_n)
            setattr(self, attr_n, np.column_stack([n[:, 0], -n[:, 2], n[:, 1]]).astype(np.float32))


class Interactive3DPreview(ctk.CTkFrame):
    """
    Viewport 3D interactivo incrustable (o de ventana completa) con controles de órbita, zoom,
    paneo, auto-giro, bordes CAD y botón '⛶ Pantalla Completa'.
    """

    def __init__(
        self,
        master,
        height: int = 215,
        show_fullscreen_btn: bool = True,
        fullscreen_parent=None,
    ):
        super().__init__(master, fg_color="#050a16", border_width=1, border_color="#1c2541", corner_radius=8, height=height)
        self.grid_propagate(False)
        self.pack_propagate(False)

        self._fullscreen_parent = fullscreen_parent or master
        self._show_fullscreen_btn = show_fullscreen_btn

        self.mesh_data: MeshRenderData | None = None
        self.current_filepath: str | None = None

        # Camera spherical orbit state
        self.yaw = -0.72       # radians
        self.pitch = 0.44      # radians
        self.zoom = 1.05
        self.pan_x = 0.0
        self.pan_y = 0.0

        self.auto_rotate = False
        self.show_edges = True
        self._is_dragging = False
        self._drag_btn = 1
        self._last_mouse = (0, 0)
        self._hq_timer_id = None
        self._spin_timer_id = None
        self._tk_img_ref = None

        self._build_ui()

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)  # Top toolbar
        self.grid_rowconfigure(1, weight=1)  # 3D Canvas

        # Top Stark Viewport Bar
        bar = ctk.CTkFrame(self, fg_color="#091326", corner_radius=0, height=30)
        bar.grid(row=0, column=0, sticky="ew", padx=1, pady=(1, 0))
        bar.pack_propagate(False)

        self.lbl_title = ctk.CTkLabel(
            bar,
            text="🧊 PREVIEW 3D INTERACTIVO",
            font=("Segoe UI", 10, "bold"),
            text_color="#00ffcc"
        )
        self.lbl_title.pack(side="left", padx=(10, 6))

        self.lbl_dims = ctk.CTkLabel(
            bar,
            text="",
            font=("Consolas", 9),
            text_color="#7f8fa6"
        )
        self.lbl_dims.pack(side="left", padx=2)

        if self._show_fullscreen_btn:
            self.btn_fullscreen = ctk.CTkButton(
                bar,
                text="⛶ Pantalla Completa",
                font=("Segoe UI", 10, "bold"),
                fg_color="#00e5ff",
                hover_color="#00b894",
                text_color="#03071e",
                height=22,
                width=124,
                corner_radius=5,
                command=self.open_fullscreen_window
            )
            self.btn_fullscreen.pack(side="right", padx=(4, 6), pady=4)

        self.btn_reset = ctk.CTkButton(
            bar,
            text="🎯",
            font=("Segoe UI", 10),
            fg_color="#162238",
            hover_color="#1f3354",
            text_color="#ecf0f1",
            width=26,
            height=22,
            corner_radius=5,
            command=self.reset_camera
        )
        self.btn_reset.pack(side="right", padx=2, pady=4)

        self.btn_edges = ctk.CTkButton(
            bar,
            text="Bordes",
            font=("Segoe UI", 9, "bold"),
            fg_color="#1c3b57",
            hover_color="#265077",
            text_color="#00e5ff",
            width=48,
            height=22,
            corner_radius=5,
            command=self.toggle_edges
        )
        self.btn_edges.pack(side="right", padx=2, pady=4)

        self.btn_spin = ctk.CTkButton(
            bar,
            text="🔄 Giro",
            font=("Segoe UI", 9, "bold"),
            fg_color="#162238",
            hover_color="#1f3354",
            text_color="#a5b1c2",
            width=52,
            height=22,
            corner_radius=5,
            command=self.toggle_auto_rotate
        )
        self.btn_spin.pack(side="right", padx=2, pady=4)

        # 3D Drawing Canvas
        self.canvas = tk.Canvas(
            self,
            bg="#050a16",
            highlightthickness=0,
            bd=0,
            cursor="fleur"
        )
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=1, pady=(0, 1))

        # Mouse interactions
        self.canvas.bind("<Configure>", lambda e: self.render_frame(high_quality=not self._is_dragging))
        self.canvas.bind("<ButtonPress-1>", self._on_press_left)
        self.canvas.bind("<B1-Motion>", self._on_drag_left)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<ButtonPress-3>", self._on_press_right)
        self.canvas.bind("<B3-Motion>", self._on_drag_right)
        self.canvas.bind("<ButtonRelease-3>", self._on_release)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Double-Button-1>", lambda e: self.open_fullscreen_window() if self._show_fullscreen_btn else self.reset_camera())

    def load_model(self, filepath: str, up_axis: str = "auto") -> bool:
        if not filepath or not os.path.exists(filepath):
            return False
        try:
            self.mesh_data = MeshRenderData(filepath, up_axis=up_axis)
            self.current_filepath = filepath
            ex = self.mesh_data.extents
            unit_lbl = "mm" if self.mesh_data.is_cad_style else "u"
            self.lbl_title.configure(text=f"🧊 {self.mesh_data.name[:24]}")
            self.lbl_dims.configure(text=f"{ex[0]:.1f}×{ex[1]:.1f}×{ex[2]:.1f} {unit_lbl}")
            self.show_edges = self.mesh_data.is_cad_style
            self._sync_edge_btn_style()
            self.reset_camera()
            return True
        except Exception as ex:
            logger.error(f"Error loading 3D preview '{filepath}': {ex}")
            self.mesh_data = None
            self.canvas.delete("all")
            w = max(200, self.canvas.winfo_width())
            h = max(120, self.canvas.winfo_height())
            self.canvas.create_text(
                w // 2, h // 2,
                text=f"No se pudo cargar vista 3D:\n{ex}",
                fill="#ff6b81",
                font=("Segoe UI", 10),
                justify="center"
            )
            return False

    def reset_camera(self):
        self.yaw = -0.72
        self.pitch = 0.44
        self.zoom = 1.05
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.render_frame(high_quality=True)

    def flip_axis(self):
        if self.mesh_data is not None:
            self.mesh_data.flip_up_axis()
            self.render_frame(high_quality=True)

    def toggle_edges(self):
        self.show_edges = not self.show_edges
        self._sync_edge_btn_style()
        self.render_frame(high_quality=True)

    def _sync_edge_btn_style(self):
        if self.show_edges:
            self.btn_edges.configure(fg_color="#1c3b57", text_color="#00e5ff")
        else:
            self.btn_edges.configure(fg_color="#162238", text_color="#7f8fa6")

    def toggle_auto_rotate(self):
        self.auto_rotate = not self.auto_rotate
        if self.auto_rotate:
            self.btn_spin.configure(fg_color="#00a8ff", text_color="#ffffff")
            self._spin_step()
        else:
            self.btn_spin.configure(fg_color="#162238", text_color="#a5b1c2")
            if self._spin_timer_id is not None:
                try:
                    self.after_cancel(self._spin_timer_id)
                except Exception:
                    pass
                self._spin_timer_id = None
            self.render_frame(high_quality=True)

    def _spin_step(self):
        if not self.auto_rotate or not self.winfo_exists():
            return
        if not self._is_dragging and self.mesh_data is not None:
            self.yaw += 0.035
            self.render_frame(high_quality=False)
        self._spin_timer_id = self.after(33, self._spin_step)

    def _on_press_left(self, event):
        self._is_dragging = True
        self._drag_btn = 1
        self._last_mouse = (event.x, event.y)

    def _on_drag_left(self, event):
        if self.mesh_data is None:
            return
        dx = event.x - self._last_mouse[0]
        dy = event.y - self._last_mouse[1]
        self._last_mouse = (event.x, event.y)
        self.yaw += dx * 0.011
        self.pitch = max(-1.50, min(1.50, self.pitch + dy * 0.011))
        self.render_frame(high_quality=False)

    def _on_press_right(self, event):
        self._is_dragging = True
        self._drag_btn = 3
        self._last_mouse = (event.x, event.y)

    def _on_drag_right(self, event):
        if self.mesh_data is None:
            return
        dx = event.x - self._last_mouse[0]
        dy = event.y - self._last_mouse[1]
        self._last_mouse = (event.x, event.y)
        self.pan_x += dx
        self.pan_y += dy
        self.render_frame(high_quality=False)

    def _on_release(self, event):
        self._is_dragging = False
        if not self.auto_rotate:
            self._schedule_hq_refine()

    def _on_wheel(self, event):
        if self.mesh_data is None:
            return "break"
        factor = 1.12 if event.delta > 0 else (1.0 / 1.12)
        self.zoom = max(0.32, min(5.0, self.zoom * factor))
        self.render_frame(high_quality=False)
        self._schedule_hq_refine()
        return "break"

    def _schedule_hq_refine(self):
        if self._hq_timer_id is not None:
            try:
                self.after_cancel(self._hq_timer_id)
            except Exception:
                pass
        self._hq_timer_id = self.after(140, lambda: self.winfo_exists() and self.render_frame(high_quality=True))

    def _compute_rotation_matrix(self) -> np.ndarray:
        cy, sy = math.cos(self.yaw), math.sin(self.yaw)
        cp, sp = math.cos(self.pitch), math.sin(self.pitch)
        # Turntable Z-up orbit: first rotate around Z by yaw, then tilt around camera X by pitch
        rz = np.array([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
        # Map world Z -> screen up (-Y_img), world Y -> camera depth (+Z_cam)
        rx = np.array([
            [1.0, 0.0, 0.0],
            [0.0, sp, cp],
            [0.0, -cp, sp],
        ], dtype=np.float32)
        # Row-vector transform V @ M:
        # Column 0 = screen right X, Column 1 = screen up Y, Column 2 = depth into camera (+ closer -> smaller z_dist)
        return rz @ rx.T

    def render_frame(self, high_quality: bool = True):
        if not self.winfo_exists():
            return
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 30 or h < 30:
            return

        if self.mesh_data is None:
            self.canvas.delete("all")
            self.canvas.create_text(
                w // 2,
                h // 2,
                text="Haz clic en un modelo de la lista inferior\npara inspeccionarlo en 3D aquí\n(Arrastrar: rotar • Rueda: zoom)",
                fill="#57606f",
                font=("Segoe UI", 10, "italic"),
                justify="center",
            )
            return

        md = self.mesh_data
        R = self._compute_rotation_matrix()  # (3, 3)
        cam_dist = 4.2
        focal = min(w, h) * 1.18 * self.zoom
        cx = w * 0.5 + self.pan_x
        cy = h * 0.52 + self.pan_y

        img = Image.new("RGB", (w, h), (5, 10, 22))
        draw = ImageDraw.Draw(img)

        # 1. Draw 3D Perspective Floor Grid at z = md.floor_z
        fz = md.floor_z - 0.02
        grid_half = 1.35
        grid_steps = np.linspace(-grid_half, grid_half, 9, dtype=np.float32)
        seg_a = np.stack([grid_steps, np.full_like(grid_steps, -grid_half), np.full_like(grid_steps, fz)], axis=1)
        seg_b = np.stack([grid_steps, np.full_like(grid_steps, grid_half), np.full_like(grid_steps, fz)], axis=1)
        seg_c = np.stack([np.full_like(grid_steps, -grid_half), grid_steps, np.full_like(grid_steps, fz)], axis=1)
        seg_d = np.stack([np.full_like(grid_steps, grid_half), grid_steps, np.full_like(grid_steps, fz)], axis=1)
        g_p1 = np.vstack([seg_a, seg_c]) @ R
        g_p2 = np.vstack([seg_b, seg_d]) @ R

        d1 = np.maximum(0.4, cam_dist - g_p1[:, 2])
        d2 = np.maximum(0.4, cam_dist - g_p2[:, 2])
        gx1 = cx + g_p1[:, 0] * (focal / d1)
        gy1 = cy - g_p1[:, 1] * (focal / d1)
        gx2 = cx + g_p2[:, 0] * (focal / d2)
        gy2 = cy - g_p2[:, 1] * (focal / d2)
        for idx_g in range(len(gx1)):
            is_center = (idx_g == 4) or (idx_g == 13)
            col_g = (24, 58, 92) if is_center else (14, 28, 48)
            draw.line([(float(gx1[idx_g]), float(gy1[idx_g])), (float(gx2[idx_g]), float(gy2[idx_g]))], fill=col_g, width=1)

        # 2. Project Mesh Vertices
        v_cam = md.verts @ R  # (N, 3): col0=right, col1=up, col2=towards_viewer_neg? Let's check depth!
        # Note: closer vertices have LARGER v_cam[:, 2] if Z_cam points toward viewer, or smaller; use consistent perspective:
        depth = np.maximum(0.35, cam_dist - v_cam[:, 2])
        inv_d = focal / depth
        sx = cx + v_cam[:, 0] * inv_d
        sy = cy - v_cam[:, 1] * inv_d

        faces = md.faces_hq if high_quality else md.faces_fast
        f_colors = md.colors_hq if high_quality else md.colors_fast
        f_normals = md.normals_hq if high_quality else md.normals_fast

        # 2D screen coordinates per triangle
        x0, y0 = sx[faces[:, 0]], sy[faces[:, 0]]
        x1, y1 = sx[faces[:, 1]], sy[faces[:, 1]]
        x2, y2 = sx[faces[:, 2]], sy[faces[:, 2]]

        # Backface culling in 2D screen space (keep front-facing + thin sheets if needed)
        cross_2d = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
        # Keep front faces; if mesh is non-watertight open surface, draw both sides!
        if md.is_cad_style:
            vis_mask = cross_2d < 0.0
            if np.count_nonzero(vis_mask) < len(faces) * 0.15:
                vis_mask = np.abs(cross_2d) > 1e-3
        else:
            vis_mask = np.abs(cross_2d) > 1e-3

        vis_idx = np.nonzero(vis_mask)[0]
        if len(vis_idx) > 0:
            # Painter's algorithm: sort far (larger depth) to near (smaller depth)
            tri_depth = (depth[faces[vis_idx, 0]] + depth[faces[vis_idx, 1]] + depth[faces[vis_idx, 2]])
            order = vis_idx[np.argsort(-tri_depth)]

            # Dual-light camera-space shading (Key light + Cyan rim light + Ambient)
            n_cam = f_normals[order] @ R
            # Flip normal toward viewer for two-sided triangles
            flip_sign = np.where(n_cam[:, 2] < 0, -1.0, 1.0)[:, None]
            n_cam = n_cam * flip_sign

            key_dir = np.array([0.42, 0.58, 0.70], dtype=np.float32)
            rim_dir = np.array([-0.65, 0.25, 0.71], dtype=np.float32)
            diff_key = np.maximum(0.0, n_cam @ key_dir)
            diff_rim = np.maximum(0.0, n_cam @ rim_dir)
            spec = np.power(np.maximum(0.0, n_cam[:, 2]), 18.0) * (0.28 if md.is_cad_style else 0.12)

            shade = (0.28 + 0.66 * diff_key + 0.20 * diff_rim)[:, None]
            rgb = np.clip(f_colors[order] * shade + spec[:, None] * 255.0, 0, 255).astype(np.uint8)

            ox0 = x0[order].astype(np.int32).tolist()
            oy0 = y0[order].astype(np.int32).tolist()
            ox1 = x1[order].astype(np.int32).tolist()
            oy1 = y1[order].astype(np.int32).tolist()
            ox2 = x2[order].astype(np.int32).tolist()
            oy2 = y2[order].astype(np.int32).tolist()
            cols = rgb.tolist()

            poly_fn = draw.polygon
            for i in range(len(order)):
                c = cols[i]
                poly_fn(
                    [(ox0[i], oy0[i]), (ox1[i], oy1[i]), (ox2[i], oy2[i])],
                    fill=(c[0], c[1], c[2]),
                )

        # 3. Crisp CAD Crease Edges Overlay
        if self.show_edges and len(md.sharp_edges) > 0:
            e0 = md.sharp_edges[:, 0]
            e1 = md.sharp_edges[:, 1]
            ex0 = sx[e0].astype(np.int32).tolist()
            ey0 = sy[e0].astype(np.int32).tolist()
            ex1 = sx[e1].astype(np.int32).tolist()
            ey1 = sy[e1].astype(np.int32).tolist()
            line_fn = draw.line
            edge_col = (145, 242, 255)
            for i in range(len(ex0)):
                line_fn([(ex0[i], ey0[i]), (ex1[i], ey1[i])], fill=edge_col, width=1)

        # 4. Corner XYZ Orientation Gizmo (bottom-left)
        gx_c, gy_c = 32, h - 30
        axis_len = 18.0
        axes_pts = np.eye(3, dtype=np.float32) @ R
        axis_meta = [(0, (255, 82, 82), "X"), (1, (46, 213, 115), "Y"), (2, (0, 229, 255), "Z")]
        for a_idx, a_col, a_lbl in axis_meta:
            ax_x = gx_c + float(axes_pts[a_idx, 0]) * axis_len
            ax_y = gy_c - float(axes_pts[a_idx, 1]) * axis_len
            draw.line([(gx_c, gy_c), (ax_x, ax_y)], fill=a_col, width=2)
            draw.text((ax_x + 2, ax_y - 6), a_lbl, fill=a_col)

        # Subtle controls hint bottom-right
        if w >= 320:
            draw.text((w - 178, h - 16), "Arrastrar: Rotar | Rueda: Zoom", fill=(75, 95, 122))

        self._tk_img_ref = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._tk_img_ref)

    def open_fullscreen_window(self):
        if not self.current_filepath or not os.path.exists(self.current_filepath):
            return
        up_ax = self.mesh_data.up_axis if self.mesh_data is not None else "auto"
        win = Fullscreen3DViewerWindow(self._fullscreen_parent, self.current_filepath, up_axis=up_ax)
        # Sync current camera angles so fullscreen opens at exact same view angle!
        if win.viewer.mesh_data is not None:
            win.viewer.yaw = self.yaw
            win.viewer.pitch = self.pitch
            win.viewer.zoom = self.zoom
            win.viewer.show_edges = self.show_edges
            win.viewer._sync_edge_btn_style()
            win.viewer.render_frame(high_quality=True)


class Fullscreen3DViewerWindow(ctk.CTkToplevel):
    """Ventana dedicada de Pantalla Completa para inspeccionar el modelo 3D con todo detalle."""

    def __init__(self, parent, filepath: str, up_axis: str = "auto"):
        super().__init__(parent)
        self.filepath = filepath
        model_title = os.path.basename(filepath)
        self.title(f"Visor 3D Stark — {model_title}")
        self.geometry("1100x760")
        self.minsize(640, 480)
        self.resizable(True, True)
        self.configure(fg_color="#050a16")

        self.lift()
        self.focus_force()
        try:
            self.attributes("-topmost", True)
            self.after(300, lambda: self.winfo_exists() and self.attributes("-topmost", False))
        except Exception:
            pass

        self._is_maximized = False
        self.bind("<F11>", lambda e: self.toggle_os_fullscreen())
        self.bind("<Escape>", lambda e: self._exit_os_fullscreen_or_close())

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)  # Top Header
        self.grid_rowconfigure(1, weight=1)  # Full Interactive 3D Viewport

        top = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541", height=48, corner_radius=0)
        top.grid(row=0, column=0, sticky="ew")
        top.pack_propagate(False)

        ctk.CTkLabel(
            top,
            text=f"🧊 VISOR 3D DEDICADO — {model_title}",
            font=("Segoe UI", 14, "bold"),
            text_color="#00ffcc"
        ).pack(side="left", padx=18)

        ctk.CTkButton(
            top,
            text="✕ Cerrar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#e84118",
            hover_color="#c23616",
            text_color="#ffffff",
            width=80,
            height=30,
            command=self.destroy
        ).pack(side="right", padx=(6, 15), pady=9)

        self.btn_max = ctk.CTkButton(
            top,
            text="🗖 Maximizar (F11)",
            font=("Segoe UI", 11, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            text_color="#ffffff",
            width=130,
            height=30,
            command=self.toggle_os_fullscreen
        )
        self.btn_max.pack(side="right", padx=6, pady=9)

        ctk.CTkButton(
            top,
            text="↕ Cambiar Eje Arriba",
            font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            text_color="#00e5ff",
            width=145,
            height=30,
            command=lambda: self.viewer.flip_axis()
        ).pack(side="right", padx=6, pady=9)

        ctk.CTkButton(
            top,
            text="📂 Abrir en App Externa",
            font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541",
            hover_color="#2f3e56",
            text_color="#ffffff",
            width=155,
            height=30,
            command=self._open_external
        ).pack(side="right", padx=6, pady=9)

        self.viewer = Interactive3DPreview(self, height=680, show_fullscreen_btn=False, fullscreen_parent=self)
        self.viewer.grid(row=1, column=0, sticky="nsew", padx=10, pady=10)
        self.after(60, lambda: self.viewer.load_model(filepath, up_axis=up_axis))

    def _open_external(self):
        try:
            if self.filepath and os.path.exists(self.filepath):
                os.startfile(self.filepath)
        except Exception:
            pass

    def toggle_os_fullscreen(self):
        self._is_maximized = not self._is_maximized
        try:
            if self._is_maximized:
                self.state("zoomed")
                self.btn_max.configure(text="🗗 Restaurar")
            else:
                self.state("normal")
                self.btn_max.configure(text="🗖 Maximizar (F11)")
        except Exception:
            self.attributes("-fullscreen", self._is_maximized)

    def _exit_os_fullscreen_or_close(self):
        if self._is_maximized:
            self.toggle_os_fullscreen()
        else:
            self.destroy()
