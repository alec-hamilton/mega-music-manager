# Library files are MP3 320 kbps CBR, and lossless originals are deleted

Every Track imported into the Library is MP3 at 320 kbps constant bitrate. Lossless downloads in any format ffmpeg can decode (FLAC, WAV, AIFF, ALAC, APE, WavPack and the rest) are encoded to it, and MP3s at 256 kbps or above are imported unchanged rather than re-encoded. Other lossy formats (AAC, Ogg and the like) are never taken, even when nothing else exists: they could only reach MP3 by re-encoding lossy audio. The Library has to play on DJ equipment of unknown age, older CDJs included, and on a phone, so playing everywhere matters more than fidelity. ALAC was rejected because older CDJs can't read it, and AIFF because it is large and gains nothing on a phone.

The lossless originals are deleted after encoding, by choice. Getting lossless back means downloading from Soulseek again, if it is still there.
