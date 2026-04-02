from setuptools import setup, find_packages

setup(
    name="nima-core",
    version="3.2.0",
    description="Biologically-inspired Dynamic Affect System for AI agents",
    long_description=open("README.md", encoding="utf-8").read()
    if __import__("os").path.exists("README.md")
    else "",
    long_description_content_type="text/markdown",
    author="NIMA Project",
    author_email="contact@nima-core.ai",
    license="MIT",
    url="https://github.com/lilubot/nima-core",
    packages=find_packages(),
    python_requires=">=3.10",
    install_requires=[
        "numpy>=1.24.0",
        "fastapi>=0.115.0",
        "uvicorn[standard]>=0.30.0",
        "pydantic>=2.0.0",
        "sqlite-vec>=0.1.7",
        "sqlean.py>=3.50.4.5",
        "requests>=2.31.0",
        "aiohttp>=3.8.0",
    ],
    extras_require={
        "vector": [
            "faiss-cpu>=1.7.4",
            "voyageai>=0.2.0",
        ],
        "dev": [
            "pytest>=7.0.0",
            "ruff>=0.1.0",
            "mypy>=1.0.0",
        ],
    },
    classifiers=[
        "Development Status :: 4 - Beta",
        "Intended Audience :: Developers",
        "Topic :: Scientific/Engineering :: Artificial Intelligence",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "License :: OSI Approved :: MIT License",
    ],
    entry_points={
        "console_scripts": [
            "nima-core=nima_core:main",
            "nima-capture=scripts.capture:main",
        ],
    },
)
