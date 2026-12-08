cask "beskar-tv-remote" do
  version "1.0.0"
  sha256 "83833dca7a1af7123f1366c4f9bc11c6f814b24749e1c00c7be1cdcdaf7b8741"

  url "https://github.com/Arielkap/beskar-tv-remote/releases/download/v#{version}/BeskarTVRemote-#{version}-arm64.dmg"
  name "Beskar TV Remote"
  desc "Native macOS Menu Bar Apple TV remote & CLI controller"
  homepage "https://github.com/Arielkap/beskar-tv-remote"

  depends_on macos: ">= :sonoma"
  depends_on arch: :arm64

  app "BeskarTVRemote.app"
  binary "#{appdir}/BeskarTVRemote.app/Contents/MacOS/beskar-tv", target: "beskar-tv"

  zap trash: [
    "~/.config/beskar-tv-remote",
    "~/Library/Logs/beskar-tv-daemon.log",
    "~/Library/Preferences/com.arielkap.BeskarTVRemote.plist",
  ]
end
