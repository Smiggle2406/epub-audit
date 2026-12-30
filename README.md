# EPUB Audit

A calibre plugin that tells you whether an EPUB is still the publisher's original, or has been edited or converted since.

![The plugin window with four copies of Oz books: one original, one edited for Apple series, one with edited details and one converted](docs/screenshot.png)

It reads the book itself, so it doesn't matter what the file is called or where it came from.

## Install

1. Download [epub-audit.zip](https://github.com/Smiggle2406/epub-audit/raw/main/epub-audit.zip). Don't unzip it.
2. In calibre, go to **Preferences > Plugins > Load plugin from file** and pick the zip.
3. Choose **The main toolbar** when it asks where to put the button, then restart calibre.

It needs calibre 7 or later. To update it, load the new zip the same way.

If you use Safari and get a folder instead of a zip, Safari unzipped it for you. Turn off **Open "safe" files after downloading** in Safari's General settings and download it again.

## Use it

Click **Check EPUB** and choose one:

- **Check newest download** looks at the newest EPUB in your Downloads folder, before you add it to calibre.
- **Check selected books** looks at the books you've selected in your library.

| Verdict | What it means |
| --- | --- |
| **Original** | There's no sign of a conversion or later changes. |
| **Original?** | The same, but there's no publisher, ISBN or shop tag either, so it could be homemade. |
| **Edited for Apple series** | Apple's series numbers were added so that it stacks in Apple Books, for example by my other plugin, [Series for Apple Books](https://github.com/Smiggle2406/series-for-apple-books). The publisher's pages look untouched. |
| **Edited (details only)** | The title, cover, series or other details were changed, but the publisher's pages look untouched. |
| **Edited** | It was changed after it was published, and that may include the pages. If it has Apple's series numbers too, both labels show. |
| **Converted** | A converter made the pages, or they came from a Kindle book, a scan or a document. |
| **Locked** | The book has DRM, so its pages can't be checked. |

## What it checks

- **Marks inside:** what calibre, Sigil, KindleUnpack and other programs leave behind, Kindle page breaks, tags that don't belong in an ebook, a shop's code that was taken out, and dates that don't add up. It only looks at the code, so a story that mentions a Kindle doesn't count.
- **Reading order:** pages that were left out, chapters that are missing or out of order, and a contents list that doesn't match.
- **Links, pictures and fonts:** anything the book points to that isn't there, and fonts that won't unlock.
- **Cover:** its size in pixels, whether it's under 1000 pixels wide, and whether it's in print colours (CMYK) or screen colours (RGB).
- **epubcheck:** the W3C's own validator, if you have Java.

## Quick fixes

- **Remove calibre's tags** takes calibre's leftovers out of the book's contents file. The series stays, because EPUB 2 has nowhere else to put it.
- **Convert cover to sRGB** converts a CMYK cover, and any other CMYK pictures, through their own colour profiles.

Both work on a copy, and nothing is saved until you press Save. **Save to calibre** keeps the file it replaces as ORIGINAL_EPUB, and never overwrites one that's already there. For a download, it saves a new file.

## epubcheck and Java

If you have Java, the plugin uses it, including the copy that comes with PyCharm, IntelliJ or Android Studio. If you don't, it skips this part and checks everything else. Java is free from [adoptium.net](https://adoptium.net/).

epubcheck isn't part of the plugin. Click **Get epubcheck** in the report once, and the plugin downloads it from [the W3C's GitHub page](https://github.com/w3c/epubcheck) (33 MB) and makes sure it's the right file. After that it runs by itself.

## Worth knowing

- The verdict comes from what's left in the file. If someone took the marks out, an edited book can look original.
- Some small publishers make their books with calibre, Sigil or Word, so theirs can say Edited or Converted straight from the shop.
- Books that you've tidied up in calibre will say Edited (details only) or Edited for Apple series. There's nothing wrong with them.
- On a Mac, calibre has to ask for permission the first time it looks in your Downloads folder.
- It never changes a book unless you press Save, and it only goes online to download epubcheck.

## If something goes wrong

I've used it on calibre 9.21 on a Mac, and it's been tested on calibre 9.21 and 7.6 on Linux. I haven't tried Windows.

Please open an issue and paste in the details from the error box. Don't attach the book.

## Build it yourself

`python3 build.py` makes the zip from the `plugin` folder. To run the tests, install lxml and Pillow and run `python3 -m unittest discover tests`.

## Credits and licence

I made this with Claude, Anthropic's AI, which wrote the code. epubcheck is made by the W3C and the DAISY Consortium. The plugin isn't connected with them, or with calibre.

GPL v3. See [LICENSE](LICENSE).
