# Exercises

> Open Public Domain Exercise Dataset in JSON format

## About this fork

This repository is a fork of [wrkout/exercises.json](https://github.com/wrkout/exercises.json) by Ollie Jennings, maintained by [off-lineLabs](https://github.com/off-lineLabs) as the exercise data source for the NutCracker app. Like the original, it is released into the public domain under the [Unlicense](LICENSE.md). The exercise data is unchanged; the rest of this README after this section is the original project's.

### Images are WebP files with a `.jpg` name

To make the images smaller, every image in `exercises/*/images/` was re-encoded from JPEG to **WebP**:

- resized to at most **720 px wide** (images narrower than that keep their size; aspect ratio is kept)
- WebP quality **75**

This took the image set from **98.7 MB to 39.5 MB** (about 60% smaller). At phone screen sizes the difference from the originals is not visible.

**The files keep their original names, including the `.jpg` extension**, so every existing path and URL still works, for example `exercises/Barbell_Squat/images/0.jpg`. Apps already released, and the `images` paths in `en/exercises.json`, rely on these names, so they were not renamed. Despite the extension, the contents are WebP. That is not a problem for image decoders, which identify the format from the file's contents rather than its name. This includes Android's `BitmapFactory` and Coil, and modern browsers. Tools that trust the extension (for example some image viewers or upload validators) may be confused. Check the first bytes of a file (`RIFF....WEBP`) if in doubt.

New images added to this fork should follow the same convention: a WebP file at most 720 px wide, named `0.jpg`, `1.jpg`, and so on.

## Motivation

I'm someone who is quite into their fitness, and have tried using many different fitness apps for building and tracking custom workouts.

Most of the apps l tried had a very small list of in-built exercises, requiring me to add custom ones to their system, or just not track the exercise within the app (defeating the purpose of the app).

My hope is that this repo changes that. l want to create a complete and extensive open dataset of exercises that sits within the public domain, with the idea that eventually all fitness tracking apps can use.

Contributions are wanted, as l know this will be too much to undertake by any one person, so please visit the [contributing guidelines](https://github.com/wrkout/exercises.json/blob/master/CONTRIBUTING.md)

## Commerical Projects?

If you are looking for a complete dataset with over 2,500+ exercises, 10,000+ images (showing muscles worked), and 3,500+ videos (showing muscles worked), which can be used in commerical projects:

[https://wrkout.xyz/](https://wrkout.xyz/)


## Scripts

1. `npm run build:json` - creates a JSON file with all exercises
2. `npm run build:psql` - creates a SQL file for PostgreSQL to load all exercises in

## GitHub Actions Workflow

A "Compile Exercises" workflow is available that can be manually triggered from the Actions tab. This workflow:
- Compiles all individual exercise.json files into a single combined file
- Stores the result in the `en/` folder (for English version)
- Commits and pushes the changes back to the repository
- Provides the file as a downloadable artifact

## Public JSON API Service

You can use the _raw_ links served by GitHub, example:

```shell
$ curl https://raw.githubusercontent.com/wrkout/exercises.json/master/exercises/Barbell_Curl/exercise.json
```

## Generate `exercises.json`

```shell
$ npm run build:json
```

This builds an `exercises.json` file which contains all exercises in a single file.

## Generate `exercises-psql.sql`

```shell
$ npm run build:psql
$ npm run build:psql -- <table name>
```

This builds an `exercises-psql.sql` file which creates and inserts all exercises into a PostgreSQL database.

## Maintainers

[@olliejennings](https://github.com/OllieJennings)
