;; Demo .kblabel file: ASCII "KBL1", little-endian u16 length, UTF-8 label,
;; then an opaque payload. Emit only the original label's half-open range.
(module
  (memory (export "memory") 2 2)
  (func (export "parse") (param $n i32) (result i32)
    (local $len i32)
    (if (i32.lt_u (local.get $n) (i32.const 6)) (then (return (i32.const 0))))
    (if (i32.ne (i32.load (i32.const 0)) (i32.const 0x314c424b))
      (then (return (i32.const 0))))
    (local.set $len (i32.load16_u (i32.const 4)))
    (if (i32.gt_u (i32.add (local.get $len) (i32.const 6)) (local.get $n))
      (then (return (i32.const 0))))
    (i32.store (i32.const 65536) (i32.const 6))
    (i32.store (i32.const 65540) (local.get $len))
    (i32.const 1)))
