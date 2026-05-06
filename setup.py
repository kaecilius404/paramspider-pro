from setuptools import setup, find_packages

setup(
    name="paramspider-pro",
    version="1.0.0",
    author="Bug Bounty Tools",
    description="Passive reconnaissance and attack surface mapping for bug bounty hunting",
    long_description=open("README.md").read(),
    long_description_content_type="text/markdown",
    packages=find_packages(),
    package_data={
        "paramspider": ["wordlist/builtin_params.txt"],
    },
    install_requires=[
        "aiohttp>=3.9.0",
        "aiofiles>=23.2.1",
        "beautifulsoup4>=4.12.0",
        "lxml>=5.1.0",
        "click>=8.1.7",
        "rich>=13.7.0",
        "tldextract>=5.1.1",
        "chardet>=5.2.0",
        "brotli>=1.1.0",
    ],
    entry_points={
        "console_scripts": [
            "paramspider=paramspider.cli:main",
        ],
    },
    python_requires=">=3.11",
    classifiers=[
        "Programming Language :: Python :: 3.11",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Topic :: Security",
    ],
)
