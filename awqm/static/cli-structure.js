"use strict";

const structureReasons = {
  NO_DASH_LINE_FOUND: "열 구분선을 찾을 수 없음",
  HEADER_MISMATCH: "필수 열 누락 또는 열 이름 불일치",
  LINE_WRAP_SUSPECTED: "머리글 또는 데이터 행 줄바꿈 의심",
  ZERO_DATA_ROWS: "합계에 해당하는 데이터 행 없음"
};

function cliStructureLines(info) {
  if (!info) return [];
  const lines = [];
  if (structureReasons[info.reason_code]) {
    lines.push(info.reason_code + " · " + structureReasons[info.reason_code]);
  }
  lines.push("전처리 전 → 후 줄 수 " + info.raw_line_count + " → " + info.clean_line_count +
             " · 최장 줄 " + info.raw_max_line_length + " → " + info.clean_max_line_length + "자");
  lines.push("페이지 표시 " + info.pager_count + "회 · ANSI 제어문자 " + info.ansi_count + "회");
  if (info.columns.length) {
    lines.push("머리글 (" + info.segment_count + "열) · " + info.columns.join(" | "));
    lines.push("열 시작 위치 · " + info.dash_starts.join(", "));
    if (info.first_row.length) {
      lines.push("첫 행 · " + info.first_row.map((cell, i) =>
        info.columns[i] + " " + (cell.empty ? "빈 셀" : cell.length + "자 " + cell.pattern)).join(" | "));
    }
  }
  return lines;
}
