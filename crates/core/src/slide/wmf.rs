//! MathType placeable WMF previews. Interpret a deliberately tiny drawing
//! subset. Never play a metafile, execute escape records, or activate OLE.
use image::{ImageFormat, RgbImage};
use std::io::Cursor;
use std::ptr::null_mut;
use windows_sys::Win32::Graphics::Gdi::*;

#[derive(Clone, Copy)]
enum Style {
    Font(i32, bool, bool),
    Pen(i32),
}
struct Canvas {
    dc: HDC,
    bmp: HBITMAP,
    previous: HGDIOBJ,
}
impl Drop for Canvas {
    fn drop(&mut self) {
        unsafe {
            SelectObject(self.dc, self.previous);
            DeleteObject(self.bmp);
            DeleteDC(self.dc);
        }
    }
}
fn word(bytes: &[u8], offset: usize) -> Option<usize> {
    Some(u16::from_le_bytes(bytes.get(offset..offset + 2)?.try_into().ok()?) as usize)
}
pub(super) fn render(bytes: &[u8]) -> Option<Vec<u8>> {
    if !bytes.starts_with(&[0xd7, 0xcd, 0xc6, 0x9a])
        || bytes.len() > 256 * 1024
        || word(bytes, 24)? != 9
    {
        return None;
    }
    let mut rest = bytes.get(40..)?;
    let mut records = Vec::new();
    let mut dims = None;
    let mut ended = false;
    for _ in 0..2048 {
        let size = u32::from_le_bytes(rest.get(..4)?.try_into().ok()?) as usize;
        let op = word(rest, 4)?;
        let len = size.checked_mul(2)?;
        let args = rest.get(6..len)?;
        if op == 0 {
            ended = true;
            break;
        }
        if op == 0x20c {
            dims = Some((word(args, 2)?, word(args, 0)?));
        }
        records.push((op, args));
        rest = rest.get(len..)?;
    }
    if !ended {
        return None;
    }
    let (w, h) = dims?;
    if !(1..32768).contains(&w) || !(1..32768).contains(&h) || records.len() == 2048 {
        return None;
    }
    let ratio = (1600. / w as f64).min(800. / h as f64).min(0.4);
    let scale = |v: usize| (v as i16 as f64 * ratio).round() as i32;
    let (width, height) = (scale(w), scale(h));
    if width < 10 || height < 8 {
        return None;
    }
    let mut info = BITMAPINFO::default();
    info.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    info.bmiHeader.biWidth = width;
    info.bmiHeader.biHeight = -height;
    let mut ptr = null_mut();
    // SAFETY: a fixed 32-bit top-down DIB with a four-byte aligned stride.
    // All calls are synchronous on this thread. No file bytes are passed
    // to GDI except one bounded text byte at a time, using local fonts.
    let mut img = RgbImage::new(width as u32, height as u32);
    unsafe {
        let dc = CreateCompatibleDC(null_mut());
        if dc.is_null() {
            return None;
        }
        let bmp = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &mut ptr, null_mut(), 0);
        if bmp.is_null() {
            DeleteDC(dc);
            return None;
        }
        let _canvas = Canvas {
            dc,
            bmp,
            previous: SelectObject(dc, bmp),
        };
        if ptr.is_null() || _canvas.previous.is_null() {
            return None;
        }
        let len = (width * height * 4) as usize;
        ptr.cast::<u8>().write_bytes(255, len);
        SetBkMode(dc, TRANSPARENT as i32);
        SetTextAlign(dc, TA_BASELINE);
        let mut slots = [None; 64];
        let mut pen = 1;
        let mut font = None;
        let (mut x, mut y) = (0, 0);
        let mut chars = 0;
        for (op, a) in records {
            match op {
                0x626 | 0x102 | 0x201 | 0x209 | 0x20b | 0x20c => continue,
                0x12e if word(a, 0)? == 25 => continue,
                0x2fb | 0x2fa => {
                    let slot = slots.iter_mut().find(|v| v.is_none())?;
                    *slot = Some(if op == 0x2fa {
                        Style::Pen(scale(word(a, 2)?).clamp(1, 12))
                    } else {
                        Style::Font(
                            scale(word(a, 0)?).abs().clamp(4, 200),
                            *a.get(10)? != 0,
                            a.get(18..)?.starts_with(b"Symbol\0"),
                        )
                    });
                }
                0x1f0 => *slots.get_mut(word(a, 0)?)? = None,
                0x12d => match (*slots.get(word(a, 0)?)?)? {
                    Style::Pen(p) => pen = p,
                    Style::Font(size, italic, symbol) => font = Some((size, italic, symbol)),
                },
                0x214 => {
                    x = word(a, 2)?;
                    y = word(a, 0)?;
                }
                0x213 => {
                    let (end_x, end_y) = (word(a, 2)?, word(a, 0)?);
                    let obj = CreatePen(PS_SOLID, pen, 0);
                    if obj.is_null() {
                        return None;
                    }
                    let old = SelectObject(dc, obj);
                    MoveToEx(dc, scale(x), scale(y), null_mut());
                    LineTo(dc, scale(end_x), scale(end_y));
                    SelectObject(dc, old);
                    DeleteObject(obj);
                    x = end_x;
                    y = end_y;
                }
                0xa32 => {
                    let (size, italic, symbol) = font?;
                    let n = word(a, 4)?;
                    chars += n;
                    let dx = 8 + n.next_multiple_of(2);
                    if chars > 4096 || word(a, 6)? != 0 || a.len() != dx + 2 * n {
                        return None;
                    }
                    let obj = CreateFontA(
                        -size,
                        0,
                        0,
                        0,
                        400,
                        italic as u32,
                        0,
                        0,
                        if symbol { 2 } else { 0 },
                        0,
                        0,
                        ANTIALIASED_QUALITY as u32,
                        0,
                        if symbol {
                            c"Symbol"
                        } else {
                            c"Times New Roman"
                        }
                        .as_ptr()
                        .cast(),
                    );
                    if obj.is_null() {
                        return None;
                    }
                    let old = SelectObject(dc, obj);
                    for i in 0..n {
                        TextOutA(dc, scale(x), scale(y), &a[8 + i], 1);
                        let p = dx + 2 * i;
                        x = x.wrapping_add(u16::from_le_bytes([a[p], a[p + 1]]) as usize);
                    }
                    SelectObject(dc, old);
                    DeleteObject(obj);
                }
                _ => return None,
            }
        }
        if chars == 0 || GdiFlush() == 0 {
            return None;
        }
        for (pixel, c) in img
            .pixels_mut()
            .zip(std::slice::from_raw_parts(ptr.cast::<u8>(), len).chunks_exact(4))
        {
            *pixel = image::Rgb([c[2], c[1], c[0]]);
        }
    }
    if img.as_raw().iter().all(|v| *v == 255) {
        return None;
    }
    let mut png = Cursor::new(Vec::new());
    img.write_to(&mut png, ImageFormat::Png).ok()?;
    Some(png.into_inner())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Vec<u8> {
        let mut file = vec![0u8; 40];
        file[..4].copy_from_slice(&[0xd7, 0xcd, 0xc6, 0x9a]);
        file[24] = 9;
        let mut record = |op: u16, params: &[u16]| {
            file.extend((3 + params.len() as u32).to_le_bytes());
            file.extend(op.to_le_bytes());
            for v in params {
                file.extend(v.to_le_bytes());
            }
        };
        record(0x20c, &[400, 800]);
        record(0x626, &[15, 0]);
        record(0x12e, &[25]);
        let mut font = [0; 25];
        font[0] = (-140i16) as u16;
        record(0x2fb, &font);
        record(0x12d, &[0]);
        record(0x214, &[240, 120]);
        record(0xa32, &[0, 0, 1, 0, b'x' as u16, 100]);
        record(0, &[]);
        file
    }
    #[test]
    fn bounded_math_preview() {
        let mut data = sample();
        let output = render(&data).unwrap();
        assert_eq!(image::load_from_memory(&output).unwrap().width(), 320);
        for i in 0..data.len() {
            assert!(render(&data[..i]).is_none());
        }
        data[40..44].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(render(&data).is_none());
        let mut unsupported = sample();
        unsupported[44..46].copy_from_slice(&0x0f43u16.to_le_bytes());
        assert!(render(&unsupported).is_none());
    }
}
