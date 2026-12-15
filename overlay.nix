final: prev: {
  # One Day pkgs will be imported here
  hello-static = final.hello.override {
    stdenv = final.pkgsStatic.stdenv;
  };
  # Upstream nixpkgs is using the 2023 release
  gargoyle = prev.gargoyle.overrideAttrs {
    src = final.fetchFromGitHub {
      owner = "garglk";
      repo = "garglk";
      rev = "2026.1.1";
      hash = "sha256-cBFsxbXQa2xqCwW6Gd90vupAykkHvRjeM5yjA383doQ=";
    };
    patches = [ ];
    version = "2026.1.1";
  };

  # vim with our settings added to its system vimrc (nixpkgs' vim doesn't read /etc/vimrc).
  # A separate name so packages that build against pkgs.vim aren't rebuilt.
  vim-glop = prev.vim.overrideAttrs (old: {
    postInstall = (old.postInstall or "") + ''
      # The installed vimrc is read-only, so write a new one in its place
      cat $out/share/vim/vimrc - > vimrc <<'EOF'

      " Load defaults.vim here, so it can't run after this file and turn the mouse back on
      runtime! defaults.vim
      let g:skip_defaults_vim = 1
      set mouse=
      set expandtab
      EOF
      rm $out/share/vim/vimrc
      mv vimrc $out/share/vim/vimrc
    '';
  });

  sway_bar_status = final.callPackage (import ./pkgs/sway_bar_status) { };
  example_bash_completion = final.callPackage (import ./pkgs/example_bash_completion) { };
  nas-verify = final.callPackage ./pkgs/nas-verify { };
  # Self-mounting single-file executables of a closure, for hosts without Nix
  squashfsBundle = final.callPackage ./pkgs/squashfs-bundle { };
  nas-verify-bundle = final.squashfsBundle { drv = final.nas-verify; };
}
