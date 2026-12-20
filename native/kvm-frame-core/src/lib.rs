use jpeg_encoder::{ColorType, Encoder};
use std::ptr;
use std::slice;

/// Stateful RGB24 framebuffer supporting incremental RFB Raw (0), CopyRect (1), and RRE (2)
/// updates, exact dirty-region tracking, 64-bit FNV-1a frame hashing, and cached JPEG encoding.
pub struct KvmFrameBuffer {
    width: u32,
    height: u32,
    rgb: Vec<u8>,
    dirty_min_x: u32,
    dirty_min_y: u32,
    dirty_max_x: u32,
    dirty_max_y: u32,
    has_dirty: bool,
    jpeg_cache: Vec<u8>,
    jpeg_cache_quality: u8,
    jpeg_valid: bool,
    hash_cache: u64,
    hash_valid: bool,
}

impl KvmFrameBuffer {
    pub fn new(width: u32, height: u32) -> Self {
        let w = width.max(1);
        let h = height.max(1);
        let total = (w as usize)
            .saturating_mul(h as usize)
            .saturating_mul(3);
        Self {
            width: w,
            height: h,
            rgb: vec![0u8; total],
            dirty_min_x: 0,
            dirty_min_y: 0,
            dirty_max_x: w,
            dirty_max_y: h,
            has_dirty: true,
            jpeg_cache: Vec::with_capacity(65536),
            jpeg_cache_quality: 0,
            jpeg_valid: false,
            hash_cache: 0,
            hash_valid: false,
        }
    }

    pub fn width(&self) -> u32 {
        self.width
    }

    pub fn height(&self) -> u32 {
        self.height
    }

    pub fn rgb_bytes(&self) -> &[u8] {
        &self.rgb
    }

    pub fn resize(&mut self, width: u32, height: u32) {
        let w = width.max(1);
        let h = height.max(1);
        if self.width == w && self.height == h {
            return;
        }
        self.width = w;
        self.height = h;
        self.rgb
            .resize((w as usize).saturating_mul(h as usize).saturating_mul(3), 0);
        self.rgb.fill(0);
        self.dirty_min_x = 0;
        self.dirty_min_y = 0;
        self.dirty_max_x = w;
        self.dirty_max_y = h;
        self.has_dirty = true;
        self.jpeg_valid = false;
        self.hash_valid = false;
    }

    pub fn reset_dirty(&mut self) {
        self.has_dirty = false;
        self.dirty_min_x = self.width;
        self.dirty_min_y = self.height;
        self.dirty_max_x = 0;
        self.dirty_max_y = 0;
    }

    #[inline]
    fn mark_dirty_pixel(&mut self, x: u32, y: u32) {
        if !self.has_dirty {
            self.has_dirty = true;
            self.dirty_min_x = x;
            self.dirty_max_x = x + 1;
            self.dirty_min_y = y;
            self.dirty_max_y = y + 1;
        } else {
            if x < self.dirty_min_x {
                self.dirty_min_x = x;
            }
            if x + 1 > self.dirty_max_x {
                self.dirty_max_x = x + 1;
            }
            if y < self.dirty_min_y {
                self.dirty_min_y = y;
            }
            if y + 1 > self.dirty_max_y {
                self.dirty_max_y = y + 1;
            }
        }
        self.jpeg_valid = false;
        self.hash_valid = false;
    }

    #[inline]
    fn mark_dirty_rect(&mut self, rx: u32, ry: u32, rw: u32, rh: u32) {
        if rw == 0 || rh == 0 {
            return;
        }
        let x2 = (rx + rw).min(self.width);
        let y2 = (ry + rh).min(self.height);
        if rx >= x2 || ry >= y2 {
            return;
        }
        if !self.has_dirty {
            self.has_dirty = true;
            self.dirty_min_x = rx;
            self.dirty_min_y = ry;
            self.dirty_max_x = x2;
            self.dirty_max_y = y2;
        } else {
            self.dirty_min_x = self.dirty_min_x.min(rx);
            self.dirty_min_y = self.dirty_min_y.min(ry);
            self.dirty_max_x = self.dirty_max_x.max(x2);
            self.dirty_max_y = self.dirty_max_y.max(y2);
        }
        self.jpeg_valid = false;
        self.hash_valid = false;
    }

    pub fn dirty_rect(&self) -> Option<(u32, u32, u32, u32)> {
        if !self.has_dirty || self.dirty_max_x <= self.dirty_min_x || self.dirty_max_y <= self.dirty_min_y {
            None
        } else {
            Some((
                self.dirty_min_x,
                self.dirty_min_y,
                self.dirty_max_x - self.dirty_min_x,
                self.dirty_max_y - self.dirty_min_y,
            ))
        }
    }

    /// Apply RFB Raw encoding (encoding 0) with 32bpp RGBX source pixels (`[R, G, B, X]`).
    /// Tracks exact pixel-level dirty bounding box so unchanged full-frame or partial tiles
    /// do not invalidate the cached JPEG or trigger false change wakeups.
    pub fn apply_raw_rgbx(
        &mut self,
        rx: u32,
        ry: u32,
        rw: u32,
        rh: u32,
        src: &[u8],
    ) -> Result<(), &'static str> {
        if rw == 0 || rh == 0 {
            return Ok(());
        }
        if rx.saturating_add(rw) > self.width || ry.saturating_add(rh) > self.height {
            return Err("Raw rectangle exceeds framebuffer dimensions");
        }
        let needed = (rw as usize)
            .checked_mul(rh as usize)
            .and_then(|px| px.checked_mul(4))
            .ok_or("Raw rectangle byte length overflow")?;
        if src.len() < needed {
            return Err("Raw pixel payload shorter than rw * rh * 4");
        }

        let fb_stride = (self.width as usize) * 3;
        let tile_src_stride = (rw as usize) * 4;
        for row in 0..(rh as usize) {
            let y = ry + (row as u32);
            let dst_row_start = (y as usize) * fb_stride + (rx as usize) * 3;
            let src_row = &src[row * tile_src_stride..(row + 1) * tile_src_stride];
            let mut row_min_dx: Option<u32> = None;
            let mut row_max_dx: u32 = 0;

            for col in 0..(rw as usize) {
                let s_off = col * 4;
                let d_off = dst_row_start + col * 3;
                let r = src_row[s_off];
                let g = src_row[s_off + 1];
                let b = src_row[s_off + 2];
                if self.rgb[d_off] != r || self.rgb[d_off + 1] != g || self.rgb[d_off + 2] != b {
                    self.rgb[d_off] = r;
                    self.rgb[d_off + 1] = g;
                    self.rgb[d_off + 2] = b;
                    let dx = col as u32;
                    if row_min_dx.is_none() {
                        row_min_dx = Some(dx);
                    }
                    row_max_dx = dx;
                }
            }
            if let Some(min_dx) = row_min_dx {
                self.mark_dirty_pixel(rx + min_dx, y);
                if row_max_dx > min_dx {
                    self.mark_dirty_pixel(rx + row_max_dx, y);
                }
            }
        }
        Ok(())
    }

    /// Apply RFB CopyRect encoding (encoding 1), overlap-safe in all 4 scroll directions.
    pub fn apply_copyrect(
        &mut self,
        dst_x: u32,
        dst_y: u32,
        rw: u32,
        rh: u32,
        src_x: u32,
        src_y: u32,
    ) -> Result<(), &'static str> {
        if rw == 0 || rh == 0 {
            return Ok(());
        }
        if dst_x.saturating_add(rw) > self.width
            || dst_y.saturating_add(rh) > self.height
            || src_x.saturating_add(rw) > self.width
            || src_y.saturating_add(rh) > self.height
        {
            return Err("CopyRect exceeds framebuffer dimensions");
        }
        if dst_x == src_x && dst_y == src_y {
            return Ok(());
        }
        let stride = (self.width as usize) * 3;
        let copy_bytes = (rw as usize) * 3;

        if dst_y > src_y {
            for row in (0..(rh as usize)).rev() {
                let s_off = ((src_y as usize) + row) * stride + (src_x as usize) * 3;
                let d_off = ((dst_y as usize) + row) * stride + (dst_x as usize) * 3;
                self.rgb.copy_within(s_off..s_off + copy_bytes, d_off);
            }
        } else {
            for row in 0..(rh as usize) {
                let s_off = ((src_y as usize) + row) * stride + (src_x as usize) * 3;
                let d_off = ((dst_y as usize) + row) * stride + (dst_x as usize) * 3;
                self.rgb.copy_within(s_off..s_off + copy_bytes, d_off);
            }
        }
        self.mark_dirty_rect(dst_x, dst_y, rw, rh);
        Ok(())
    }

    pub fn fill_solid_rgb(
        &mut self,
        rx: u32,
        ry: u32,
        rw: u32,
        rh: u32,
        r: u8,
        g: u8,
        b: u8,
    ) -> Result<(), &'static str> {
        if rw == 0 || rh == 0 {
            return Ok(());
        }
        if rx.saturating_add(rw) > self.width || ry.saturating_add(rh) > self.height {
            return Err("Solid rectangle exceeds framebuffer dimensions");
        }
        let stride = (self.width as usize) * 3;
        let mut any_changed = false;
        for row in 0..(rh as usize) {
            let row_start = ((ry as usize) + row) * stride + (rx as usize) * 3;
            for col in 0..(rw as usize) {
                let off = row_start + col * 3;
                if self.rgb[off] != r || self.rgb[off + 1] != g || self.rgb[off + 2] != b {
                    self.rgb[off] = r;
                    self.rgb[off + 1] = g;
                    self.rgb[off + 2] = b;
                    any_changed = true;
                }
            }
        }
        if any_changed {
            self.mark_dirty_rect(rx, ry, rw, rh);
        }
        Ok(())
    }

    /// Apply RFB RRE (Rise-and-Run-length Encoding, encoding 2) with 32bpp RGBX pixels.
    /// Payload layout: `n_subrects: u32 BE` + `bg: [u8; 4]` + `n_subrects * (fg: [u8; 4], x: u16 BE, y: u16 BE, w: u16 BE, h: u16 BE)`.
    pub fn apply_rre_rgbx(
        &mut self,
        rx: u32,
        ry: u32,
        rw: u32,
        rh: u32,
        payload: &[u8],
    ) -> Result<(), &'static str> {
        if payload.len() < 8 {
            return Err("RRE payload shorter than 8-byte header");
        }
        if rx.saturating_add(rw) > self.width || ry.saturating_add(rh) > self.height {
            return Err("RRE bounding rectangle exceeds framebuffer dimensions");
        }
        let n_sub = u32::from_be_bytes([payload[0], payload[1], payload[2], payload[3]]) as usize;
        let expected_len = 8usize
            .checked_add(n_sub.checked_mul(12).ok_or("RRE subrect count overflow")?)
            .ok_or("RRE payload length overflow")?;
        if payload.len() < expected_len {
            return Err("RRE payload truncated");
        }
        self.fill_solid_rgb(rx, ry, rw, rh, payload[4], payload[5], payload[6])?;
        let mut cursor = 8usize;
        for _ in 0..n_sub {
            let fg_r = payload[cursor];
            let fg_g = payload[cursor + 1];
            let fg_b = payload[cursor + 2];
            let sx = u16::from_be_bytes([payload[cursor + 4], payload[cursor + 5]]) as u32;
            let sy = u16::from_be_bytes([payload[cursor + 6], payload[cursor + 7]]) as u32;
            let sw = u16::from_be_bytes([payload[cursor + 8], payload[cursor + 9]]) as u32;
            let sh = u16::from_be_bytes([payload[cursor + 10], payload[cursor + 11]]) as u32;
            cursor += 12;
            if sx.saturating_add(sw) > rw || sy.saturating_add(sh) > rh {
                return Err("RRE subrectangle exceeds tile bounds");
            }
            self.fill_solid_rgb(rx + sx, ry + sy, sw, sh, fg_r, fg_g, fg_b)?;
        }
        Ok(())
    }

    pub fn frame_hash(&mut self) -> u64 {
        if self.hash_valid {
            return self.hash_cache;
        }
        // Fast 64-bit FNV-1a folded over 8-byte words
        let mut h: u64 = 0xcbf29ce484222325;
        let prime: u64 = 0x100000001b3;
        let mut chunks = self.rgb.chunks_exact(8);
        for chunk in &mut chunks {
            let word = u64::from_le_bytes([
                chunk[0], chunk[1], chunk[2], chunk[3], chunk[4], chunk[5], chunk[6], chunk[7],
            ]);
            h ^= word;
            h = h.wrapping_mul(prime);
        }
        for &b in chunks.remainder() {
            h ^= b as u64;
            h = h.wrapping_mul(prime);
        }
        self.hash_cache = h;
        self.hash_valid = true;
        h
    }

    pub fn encode_jpeg(&mut self, quality: u8) -> Result<&[u8], &'static str> {
        let q = quality.clamp(1, 100);
        if self.jpeg_valid && self.jpeg_cache_quality == q && !self.jpeg_cache.is_empty() {
            return Ok(&self.jpeg_cache);
        }
        if self.width > u16::MAX as u32 || self.height > u16::MAX as u32 {
            return Err("Framebuffer dimensions exceed JPEG 65535 limit");
        }
        self.jpeg_cache.clear();
        let encoder = Encoder::new(&mut self.jpeg_cache, q);
        encoder
            .encode(
                &self.rgb,
                self.width as u16,
                self.height as u16,
                ColorType::Rgb,
            )
            .map_err(|_| "JPEG encode failed")?;
        self.jpeg_cache_quality = q;
        self.jpeg_valid = true;
        Ok(&self.jpeg_cache)
    }
}

#[no_mangle]
pub extern "C" fn kvm_fb_new(width: u32, height: u32) -> *mut KvmFrameBuffer {
    if width == 0 || height == 0 || width > 16384 || height > 16384 {
        return ptr::null_mut();
    }
    Box::into_raw(Box::new(KvmFrameBuffer::new(width, height)))
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_free(fb: *mut KvmFrameBuffer) {
    if !fb.is_null() {
        drop(Box::from_raw(fb));
    }
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_resize(fb: *mut KvmFrameBuffer, width: u32, height: u32) -> i32 {
    let Some(buf) = fb.as_mut() else {
        return -1;
    };
    if width == 0 || height == 0 || width > 16384 || height > 16384 {
        return -2;
    }
    buf.resize(width, height);
    0
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_reset_dirty(fb: *mut KvmFrameBuffer) {
    if let Some(buf) = fb.as_mut() {
        buf.reset_dirty();
    }
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_apply_raw_rgbx(
    fb: *mut KvmFrameBuffer,
    rx: u32,
    ry: u32,
    rw: u32,
    rh: u32,
    src_ptr: *const u8,
    src_len: usize,
) -> i32 {
    let Some(buf) = fb.as_mut() else {
        return -1;
    };
    if src_ptr.is_null() && src_len > 0 {
        return -2;
    }
    let slice = if src_len == 0 {
        &[]
    } else {
        slice::from_raw_parts(src_ptr, src_len)
    };
    match buf.apply_raw_rgbx(rx, ry, rw, rh, slice) {
        Ok(()) => 0,
        Err(_) => -3,
    }
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_apply_copyrect(
    fb: *mut KvmFrameBuffer,
    dst_x: u32,
    dst_y: u32,
    rw: u32,
    rh: u32,
    src_x: u32,
    src_y: u32,
) -> i32 {
    let Some(buf) = fb.as_mut() else {
        return -1;
    };
    match buf.apply_copyrect(dst_x, dst_y, rw, rh, src_x, src_y) {
        Ok(()) => 0,
        Err(_) => -3,
    }
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_apply_rre_rgbx(
    fb: *mut KvmFrameBuffer,
    rx: u32,
    ry: u32,
    rw: u32,
    rh: u32,
    payload_ptr: *const u8,
    payload_len: usize,
) -> i32 {
    let Some(buf) = fb.as_mut() else {
        return -1;
    };
    if payload_ptr.is_null() || payload_len < 8 {
        return -2;
    }
    let slice = slice::from_raw_parts(payload_ptr, payload_len);
    match buf.apply_rre_rgbx(rx, ry, rw, rh, slice) {
        Ok(()) => 0,
        Err(_) => -3,
    }
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_dirty_rect(fb: *const KvmFrameBuffer, out_rect: *mut u32) -> i32 {
    let Some(buf) = fb.as_ref() else {
        return -1;
    };
    let Some((x, y, w, h)) = buf.dirty_rect() else {
        return 0;
    };
    if !out_rect.is_null() {
        let out = slice::from_raw_parts_mut(out_rect, 4);
        out[0] = x;
        out[1] = y;
        out[2] = w;
        out[3] = h;
    }
    1
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_frame_hash(fb: *mut KvmFrameBuffer) -> u64 {
    let Some(buf) = fb.as_mut() else {
        return 0;
    };
    buf.frame_hash()
}

#[no_mangle]
pub unsafe extern "C" fn kvm_fb_encode_jpeg(
    fb: *mut KvmFrameBuffer,
    quality: u8,
    out_ptr: *mut *const u8,
    out_len: *mut usize,
) -> i32 {
    let Some(buf) = fb.as_mut() else {
        return -1;
    };
    if out_ptr.is_null() || out_len.is_null() {
        return -2;
    }
    match buf.encode_jpeg(quality) {
        Ok(bytes) => {
            *out_ptr = bytes.as_ptr();
            *out_len = bytes.len();
            0
        }
        Err(_) => -3,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_raw_copyrect_rre_and_jpeg_cache() {
        let mut fb = KvmFrameBuffer::new(8, 8);
        fb.reset_dirty();
        assert_eq!(fb.dirty_rect(), None);

        // Paint 4x4 top-left block via Raw RGBX
        let raw_tile = [0x20u8, 0x60, 0xA0, 0x00].repeat(16);
        fb.apply_raw_rgbx(0, 0, 4, 4, &raw_tile).unwrap();
        assert_eq!(fb.dirty_rect(), Some((0, 0, 4, 4)));
        let h1 = fb.frame_hash();

        // Applying identical pixels again after reset_dirty yields None dirty_rect
        fb.reset_dirty();
        fb.apply_raw_rgbx(0, 0, 4, 4, &raw_tile).unwrap();
        assert_eq!(fb.dirty_rect(), None);
        assert_eq!(fb.frame_hash(), h1);

        // Overlap-safe CopyRect downward/rightward by (2, 2)
        fb.apply_copyrect(2, 2, 4, 4, 0, 0).unwrap();
        assert_eq!(fb.dirty_rect(), Some((2, 2, 4, 4)));
        assert_ne!(fb.frame_hash(), h1);

        // RRE with 1 subrectangle
        let mut rre = Vec::new();
        rre.extend_from_slice(&1u32.to_be_bytes());
        rre.extend_from_slice(&[10, 20, 30, 0]); // bg
        rre.extend_from_slice(&[240, 120, 60, 0]); // fg
        rre.extend_from_slice(&1u16.to_be_bytes()); // sx
        rre.extend_from_slice(&1u16.to_be_bytes()); // sy
        rre.extend_from_slice(&2u16.to_be_bytes()); // sw
        rre.extend_from_slice(&2u16.to_be_bytes()); // sh
        fb.apply_rre_rgbx(4, 4, 4, 4, &rre).unwrap();

        let jpg = fb.encode_jpeg(85).unwrap();
        assert!(jpg.starts_with(&[0xFF, 0xD8]));
        assert!(jpg.ends_with(&[0xFF, 0xD9]));
    }
}
