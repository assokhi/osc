// Shared look for every osc plan PDF. Each doc: #import "template.typ": * then #show: doc.with(...)

#let accent = rgb("#1e3a8a")
#let muted = rgb("#4b5563")
#let soft = rgb("#eef2ff")
#let warnbg = rgb("#fef3c7")
#let warnfg = rgb("#92400e")

#let doc(title: "", number: "", owner: "", body) = {
  set document(title: "osc · " + title, author: "osc project")
  set page(
    paper: "a4",
    margin: (x: 2.2cm, top: 2.4cm, bottom: 2.2cm),
    header: context {
      if counter(page).get().first() > 1 [
        #set text(8.5pt, fill: muted)
        osc plan #h(1fr) #number · #title
        #v(-6pt)
        #line(length: 100%, stroke: 0.4pt + muted)
      ]
    },
    footer: context [
      #set text(8.5pt, fill: muted)
      v0.1 · 2026-09-25 #h(1fr) #counter(page).display("1 / 1", both: true)
    ],
  )
  set text(font: ("Segoe UI", "Calibri"), size: 10.5pt, lang: "en")
  set par(justify: false, leading: 0.68em, spacing: 1.05em)
  set heading(numbering: "1.1")
  show heading.where(level: 1): it => {
    v(0.9em)
    set text(15pt, fill: accent, weight: "bold")
    it
    v(0.2em)
  }
  show heading.where(level: 2): it => {
    v(0.5em)
    set text(12pt, fill: accent)
    it
  }
  show raw.where(block: true): it => block(
    fill: rgb("#f3f4f6"), inset: 8pt, radius: 3pt, width: 100%,
    text(font: "Consolas", size: 9pt, it),
  )
  show raw.where(block: false): it => text(font: "Consolas", size: 9.5pt, it)
  set table(stroke: 0.4pt + rgb("#d1d5db"), inset: 6pt)
  show table.cell.where(y: 0): set text(weight: "bold", fill: accent)

  // Title block
  block(width: 100%, fill: accent, inset: (x: 16pt, y: 18pt), radius: 4pt)[
    #set text(fill: white)
    #text(10pt)[osc · personal cloud · plan document #number]
    #v(2pt)
    #text(22pt, weight: "bold")[#title]
    #v(2pt)
    #text(10pt)[Owner hat: #owner · Status: draft for review · 2026-09-25]
  ]
  v(0.6em)
  outline(depth: 1, indent: 1em, title: text(11pt, fill: accent)[Contents])
  v(0.4em)
  body
}

// Callouts
#let note(body) = block(fill: soft, inset: 9pt, radius: 3pt, width: 100%, body)
#let warn(body) = block(fill: warnbg, inset: 9pt, radius: 3pt, width: 100%,
  text(fill: warnfg)[*Critical:* ] + body)
#let gate(body) = block(stroke: 1pt + accent, inset: 9pt, radius: 3pt, width: 100%,
  text(fill: accent, weight: "bold")[Exit gate: ] + body)
