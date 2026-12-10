{
  description = "Evalfinity";
  inputs.nixpkgs.url = "github:nixos/nixpkgs/332be32d7d0c4a8958a51915e145e99171b16107";
  outputs = { self, nixpkgs }:
  let
    pkgs = import nixpkgs { system = "x86_64-linux"; };
  in {
    devShells.x86_64-linux.default = pkgs.mkShell {
      # uv builds .venv on this Python; ImageMagick renders SVG drafts to PNG
      packages = with pkgs; [
        python314
        uv
        imagemagick
        ruff
        black
        pyright
      ];
      DEV_SHELL = "Evalfinity";
      UV_PYTHON = "${pkgs.python314}/bin/python3";
      UV_PYTHON_DOWNLOADS = "never";
      shellHook = ''
        if [ -d .venv ]; then
          export VIRTUAL_ENV="$PWD/.venv"
          export PATH="$PWD/.venv/bin:$PATH"
        fi
        [[ $- == *i* ]] && exec zsh
      '';
    };
  };
}
