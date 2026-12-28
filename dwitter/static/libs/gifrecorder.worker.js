// GIF encoder for dweet recordings. Loaded as a worker by
// templates/dweet/dweet.html, and only when a recording starts.
//
// In:  {frame: ArrayBuffer (RGBA, transferred), width, height, delay (in
//      hundredths of a second)} per captured frame, then {encode: true}.
// Out: {gif: ArrayBuffer (transferred)}, or {gif: null} if there were no frames.
//
// The file stays small because all frames share one palette and every frame
// after the first only stores the rectangle that changed, with the unchanged
// pixels inside it written as transparent.
'use strict';

var MAX_COLORS = 255; // One palette entry is kept for "unchanged"

var width = 0;
var height = 0;
// Frames are kept as 16-bit colours (5 bits red, 6 green, 5 blue): half the
// memory of RGBA, and the palette is chosen at that precision anyway.
var frames = [];
var delays = [];
// How often each 16-bit colour occurs, and the sum of the real colours in it
var counts = new Uint32Array(65536);
var sums = [new Float64Array(65536), new Float64Array(65536), new Float64Array(65536)];

onmessage = function (event) {
  if (event.data.frame) {
    width = event.data.width;
    height = event.data.height;
    addFrame(new Uint32Array(event.data.frame), event.data.delay);
  } else if (event.data.encode) {
    var gif = frames.length ? encode() : null;
    postMessage({ gif: gif }, gif ? [gif] : []);
  }
};

function addFrame(rgba, delay) {
  var n = rgba.length;
  var frame = new Uint16Array(n);
  var count = counts, red = sums[0], green = sums[1], blue = sums[2];
  for (var i = 0; i < n; i++) {
    var v = rgba[i]; // Little-endian: 0xAABBGGRR
    var r = v & 255, g = v >>> 8 & 255, b = v >>> 16 & 255;
    var key = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3;
    frame[i] = key;
    count[key]++;
    red[key] += r;
    green[key] += g;
    blue[key] += b;
  }
  var previous = frames[frames.length - 1];
  if (previous && same(previous, frame)) {
    // A still picture costs no memory: the previous frame is shown for longer
    delays[delays.length - 1] += delay;
    return;
  }
  frames.push(frame);
  delays.push(delay);
}

function same(a, b) {
  for (var i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

// Picks up to MAX_COLORS colours for the whole recording (median cut, splitting
// at the mean) and returns {colors: [[r, g, b], ...], lookup: 16-bit colour -> index}.
function buildPalette() {
  var keys = [];
  for (var key = 0; key < 65536; key++) {
    if (counts[key]) keys.push(key);
  }
  keys = Int32Array.from(keys);
  var channels = sums.map(function (sum) {
    var mean = new Float32Array(65536);
    for (var i = 0; i < keys.length; i++) mean[keys[i]] = sum[keys[i]] / counts[keys[i]];
    return mean;
  });
  // The eye is most sensitive to green and least to blue
  var weights = [0.3, 0.59, 0.11];

  // A box is the keys[lo..hi) range. It is scored by how much its colours
  // differ along its widest channel, so the worst box is split first.
  function makeBox(lo, hi) {
    var box = { lo: lo, hi: hi, score: 0, channel: 0, mean: [0, 0, 0] };
    var total = 0;
    for (var i = lo; i < hi; i++) total += counts[keys[i]];
    for (var c = 0; c < 3; c++) {
      var sum = 0, squares = 0;
      for (i = lo; i < hi; i++) {
        var value = channels[c][keys[i]], count = counts[keys[i]];
        sum += value * count;
        squares += value * value * count;
      }
      box.mean[c] = sum / total;
      var score = (squares - sum * sum / total) * weights[c];
      if (score > box.score) {
        box.score = score;
        box.channel = c;
      }
    }
    return box;
  }

  var boxes = [makeBox(0, keys.length)];
  while (boxes.length < MAX_COLORS) {
    var worst = 0;
    for (var i = 1; i < boxes.length; i++) {
      if (boxes[i].score > boxes[worst].score) worst = i;
    }
    var box = boxes[worst];
    if (box.hi - box.lo < 2 || box.score <= 0) break;
    var channel = channels[box.channel];
    keys.subarray(box.lo, box.hi).sort(function (a, b) {
      return channel[a] - channel[b];
    });
    var split = box.lo + 1;
    while (split < box.hi - 1 && channel[keys[split]] <= box.mean[box.channel]) split++;
    boxes[worst] = makeBox(box.lo, split);
    boxes.push(makeBox(split, box.hi));
  }

  var lookup = new Uint8Array(65536);
  var colors = boxes.map(function (box, index) {
    for (var i = box.lo; i < box.hi; i++) lookup[keys[i]] = index;
    return box.mean.map(Math.round);
  });
  return { colors: colors, lookup: lookup };
}

function encode() {
  var palette = buildPalette();
  var transparent = palette.colors.length;
  var colorBits = 1;
  while (1 << colorBits <= transparent) colorBits++;
  var codeSize = Math.max(2, colorBits);

  var out = new Uint8Array(1 << 20);
  var pos = 0;
  function reserve(bytes) {
    if (pos + bytes <= out.length) return;
    var bigger = new Uint8Array(Math.max(out.length * 2, pos + bytes));
    bigger.set(out.subarray(0, pos));
    out = bigger;
  }
  function bytes() {
    reserve(arguments.length);
    for (var i = 0; i < arguments.length; i++) out[pos++] = arguments[i];
  }
  function short(value) {
    bytes(value & 255, value >> 8);
  }

  bytes(0x47, 0x49, 0x46, 0x38, 0x39, 0x61); // "GIF89a"
  short(width);
  short(height);
  bytes(0xf0 | colorBits - 1, 0, 0); // Global colour table of 2^colorBits entries
  for (var i = 0; i < 1 << colorBits; i++) {
    var color = palette.colors[i] || [0, 0, 0];
    bytes(color[0], color[1], color[2]);
  }
  // Loop forever: application extension "NETSCAPE2.0"
  bytes(0x21, 0xff, 11, 78, 69, 84, 83, 67, 65, 80, 69, 50, 46, 48, 3, 1, 0, 0, 0);

  var w = width, h = height, lookup = palette.lookup;
  var n = w * h;
  var shown = new Uint8Array(n); // What the viewer has on screen so far
  var changes = new Uint8Array(n); // The frame being written
  var delayPos = 0;
  var delay = 0;

  for (var f = 0; f < frames.length; f++) {
    var frame = frames[f];
    frames[f] = null; // Let the memory go as soon as a frame is written
    var x0 = w, y0 = h, x1 = -1, y1 = -1;
    for (var y = 0, p = 0; y < h; y++) {
      for (var x = 0; x < w; x++, p++) {
        var index = lookup[frame[p]];
        if (f && index === shown[p]) {
          changes[p] = transparent;
        } else {
          changes[p] = shown[p] = index;
          if (x < x0) x0 = x;
          if (x > x1) x1 = x;
          if (y < y0) y0 = y;
          y1 = y;
        }
      }
    }
    if (x1 < 0) {
      // Nothing visible changed: show the previous frame for longer
      delay += delays[f];
      out[delayPos] = delay & 255;
      out[delayPos + 1] = delay >> 8;
      continue;
    }
    // Graphic control extension: keep this frame in place for the next one
    // to draw over, and (after the first frame) use the transparent colour.
    delay = delays[f];
    bytes(0x21, 0xf9, 4, f ? 5 : 4);
    delayPos = pos;
    short(delay);
    bytes(f ? transparent : 0, 0);
    // Image descriptor, no local colour table
    bytes(0x2c);
    short(x0);
    short(y0);
    short(x1 - x0 + 1);
    short(y1 - y0 + 1);
    bytes(0, codeSize);
    compress(x0, y0, x1 - x0 + 1, y1 - y0 + 1);
  }
  bytes(0x3b);
  return out.buffer.slice(0, pos);

  // LZW-compresses a rectangle of `changes` as GIF data sub-blocks
  function compress(left, top, w, h) {
    var stride = width, pixels = changes;
    // The 12-bit codes can never take more than 1.5 bytes per pixel
    reserve(w * h * 2 + 1024);
    var clear = 1 << codeSize;
    var end = clear + 1;
    var next, bits;
    // Hash table from (prefix code << 8 | pixel) to the code for that sequence
    var tableKeys = new Int32Array(16384);
    var tableCodes = new Int32Array(16384);
    var acc = 0, accBits = 0;
    var block = pos++; // Each sub-block starts with its length, filled in later

    function emit(code) {
      acc |= code << accBits;
      accBits += bits;
      while (accBits >= 8) {
        out[pos++] = acc & 255;
        acc >>>= 8;
        accBits -= 8;
        if (pos - block === 256) {
          out[block] = 255;
          block = pos++;
        }
      }
    }
    function reset() {
      tableKeys.fill(-1);
      next = end + 1;
      bits = codeSize + 1;
    }

    reset();
    emit(clear);
    var prefix = -1;
    for (var y = top; y < top + h; y++) {
      var p = y * stride + left;
      for (var rowEnd = p + w; p < rowEnd; p++) {
        var pixel = pixels[p];
        if (prefix < 0) {
          prefix = pixel;
          continue;
        }
        var key = prefix << 8 | pixel;
        var slot = Math.imul(key, 0x9e3779b1) >>> 18;
        while (tableKeys[slot] !== key && tableKeys[slot] !== -1) slot = slot + 1 & 16383;
        if (tableKeys[slot] === key) {
          prefix = tableCodes[slot];
          continue;
        }
        emit(prefix);
        prefix = pixel;
        if (next === 4096) {
          emit(clear);
          reset();
          continue;
        }
        // The decoder is one code behind, so the width grows before the
        // code that needs it is added
        if (next === 1 << bits) bits++;
        tableKeys[slot] = key;
        tableCodes[slot] = next++;
      }
    }
    emit(prefix);
    if (next === 1 << bits && bits < 12) bits++;
    emit(end);
    if (accBits) out[pos++] = acc & 255;
    out[block] = pos - block - 1;
    if (out[block]) out[pos++] = 0;
  }
}
